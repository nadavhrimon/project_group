"""
csp.py
------
Stage B of the solver: Crew (driver) Scheduling.

For each block produced by the VSP we build one driver duty.  Building
a duty means choosing:
    * shift_start_min and shift_end_min on the 15-minute grid such that
      shift_end - shift_start is in [shift_min, shift_max] (8-11 hours)
    * a back-deadhead that lands exactly on shift_end_min
    * a meal break that satisfies the alpha / beta / break_length rules
    * the full ordered activity list (deadheads, services, waits, break)

If no shift configuration lets us fit the mandatory break, the block is
split at its longest inter-trip gap and each piece is processed as its
own duty (sharing the same vehicle is then up to the vehicle-packing
step at the end).

After all duties are built we run a small greedy interval-coloring
algorithm to assign duties to physical vehicles.

This file deliberately uses plain Python and clear, named helpers.
There is no ILP here on purpose: once the block and the parameters are
fixed, building one duty is deterministic - we just have to enumerate
the small set of legal shift bounds and pick the cheapest one that
admits a break.
"""

from .solution import (
    make_deadhead, make_service, make_wait, make_break, build_duty,
)


# ---------------------------------------------------------------------------
# 15-minute grid helpers
# ---------------------------------------------------------------------------

GRID = 15  # minutes (the assignment requires shift start AND length on this grid)


def floor_to_grid(t, grid=GRID):
    """Largest multiple of `grid` that is <= t."""
    return (t // grid) * grid


def ceil_to_grid(t, grid=GRID):
    """Smallest multiple of `grid` that is >= t."""
    return -((-t) // grid) * grid


# ---------------------------------------------------------------------------
# Natural depot-to-depot window of a block
# ---------------------------------------------------------------------------

def natural_window(instance, block):
    """
    Earliest depot departure and latest depot arrival required by the
    block's trips, assuming a single duty performs them all.

    Note: travel times are time-dependent, so this is only an estimate;
    the actual shift bounds chosen later may use slightly different
    bucket durations.  That is fine because we re-fetch the durations
    when we finalize the activity list.
    """
    first = instance.trips[block[0]]
    last  = instance.trips[block[-1]]
    last_end = instance.trip_end_min(last)
    out_dh   = instance.travel.minutes("D", first["origin"],
                                       first["departure_min"])
    back_dh  = instance.travel.minutes(last["destination"], "D", last_end)
    return first["departure_min"] - out_dh, last_end + back_dh


# ---------------------------------------------------------------------------
# Find a back-deadhead that lands exactly on a target shift_end_min
# ---------------------------------------------------------------------------

def back_deadhead_landing_at(travel, terminal, earliest_start, target_shift_end):
    """
    Find s and d such that:
        s >= earliest_start,
        d == travel(terminal -> D) departing at s,
        s + d == target_shift_end.

    Returns (s, d) or None.

    The travel-time buckets make this a fixed-point problem.  In the
    typical case where both s and target_shift_end lie in the same
    bucket the first guess (s = target_shift_end - d_guess) already
    works.  Otherwise we scan a short range around the guess.
    """
    d_guess = travel.minutes(terminal, "D", target_shift_end)
    s_guess = target_shift_end - d_guess
    if s_guess >= earliest_start:
        d_check = travel.minutes(terminal, "D", s_guess)
        if s_guess + d_check == target_shift_end:
            return s_guess, d_check

    # Fallback: scan a small range (buckets are at least a few minutes
    # wide, so a 60-minute scan is plenty).
    for s in range(max(earliest_start, target_shift_end - 90),
                   target_shift_end + 1):
        d = travel.minutes(terminal, "D", s)
        if s + d == target_shift_end:
            return s, d

    return None


# ---------------------------------------------------------------------------
# Enumerate valid shift configurations for a block
# ---------------------------------------------------------------------------

def generate_shift_configs(natural_start, natural_end, shift_min, shift_max):
    """
    Yield all (shift_start, shift_end) pairs that:
        * are multiples of GRID
        * contain the natural window
        * have shift_end - shift_start in [shift_min, shift_max]

    Results are sorted by total shift duration so the caller, by trying
    them in order, first sees the SHORTEST legal shift (which is also
    the cheapest in driver wage).
    """
    earliest_start_max = floor_to_grid(natural_start)  # latest legal shift_start
    earliest_end_min   = ceil_to_grid(natural_end)     # earliest legal shift_end
    latest_end         = earliest_start_max + shift_max  # furthest we can stretch the right side

    configs = []
    for shift_end in range(earliest_end_min, latest_end + GRID, GRID):
        s_lower = max(0, shift_end - shift_max)
        s_upper = min(earliest_start_max, shift_end - shift_min)
        # Round s_lower up to the grid (s_upper is already on the grid).
        s_lower = ceil_to_grid(s_lower)
        for shift_start in range(s_lower, s_upper + GRID, GRID):
            if shift_start <= s_upper:
                configs.append((shift_start, shift_end))

    # Sort: prefer shortest duration; tiebreak by earliest start.
    configs.sort(key=lambda c: (c[1] - c[0], c[0]))
    return configs


# ---------------------------------------------------------------------------
# Build the activity list for a chosen shift (no break yet)
# ---------------------------------------------------------------------------

def build_activity_list_no_break(instance, block,
                                  shift_start, shift_end,
                                  back_s, back_d):
    """
    Build the list of activities for the duty, except for the break.

    Order is always:
        1) outbound deadhead D -> origin(first_trip)
        2) optional wait at origin until first_trip departs
        3) for each trip:    service activity, then optional wait at the
                              destination until the next trip departs
        4) optional wait at last destination before the back deadhead
        5) back deadhead destination(last_trip) -> D
    """
    trips = instance.trips
    travel = instance.travel
    activities = []

    first = trips[block[0]]
    out_dur  = travel.minutes("D", first["origin"], shift_start)
    arrival  = shift_start + out_dur

    activities.append(make_deadhead("D", first["origin"], shift_start, arrival))
    if arrival < first["departure_min"]:
        activities.append(
            make_wait(first["origin"], arrival, first["departure_min"])
        )

    for k, trip_idx in enumerate(block):
        trip = trips[trip_idx]
        dep = trip["departure_min"]
        end = instance.trip_end_min(trip)
        activities.append(make_service(trip["trip_id"], dep, end))

        if k < len(block) - 1:
            next_dep = trips[block[k + 1]]["departure_min"]
            if next_dep > end:
                activities.append(make_wait(trip["destination"], end, next_dep))

    last = trips[block[-1]]
    last_end_real = instance.trip_end_min(last)
    if back_s > last_end_real:
        activities.append(
            make_wait(last["destination"], last_end_real, back_s)
        )

    activities.append(
        make_deadhead(last["destination"], "D", back_s, shift_end)
    )
    return activities


# ---------------------------------------------------------------------------
# Place the mandatory meal break
# ---------------------------------------------------------------------------

def insert_break(activities, shift_start, shift_end, params):
    """
    Try to insert a single break activity by splitting one of the
    existing wait activities.  The break must:
        * be exactly break_length_hours * 60 minutes long
        * start  >= shift_start + alpha
        * end    <= shift_end   - beta
        * lie entirely inside ONE existing wait activity

    Returns (new_activities, break_start, break_end, location) on
    success, or None if no wait can accommodate the break.
    """
    break_len = params["break_length_hours"] * 60
    alpha     = params["break_min_from_start_hours"] * 60
    beta      = params["break_min_from_end_hours"] * 60

    window_lo = shift_start + alpha               # earliest break_start
    window_hi = shift_end   - beta - break_len    # latest   break_start
    if window_lo > window_hi:
        return None

    for k, act in enumerate(activities):
        if act["type"] != "wait":
            continue
        bs_lo = max(act["start_min"], window_lo)
        bs_hi = min(act["end_min"] - break_len, window_hi)
        if bs_lo > bs_hi:
            continue

        b_start = bs_lo
        b_end   = b_start + break_len
        loc     = act["at"]

        # Replace the wait with: (optional wait before)(break)(optional wait after)
        new_acts = []
        if act["start_min"] < b_start:
            new_acts.append(make_wait(loc, act["start_min"], b_start))
        new_acts.append(make_break(loc, b_start, b_end))
        if b_end < act["end_min"]:
            new_acts.append(make_wait(loc, b_end, act["end_min"]))

        return (activities[:k] + new_acts + activities[k + 1:],
                b_start, b_end, loc)

    return None


# ---------------------------------------------------------------------------
# Build a duty from a block (trying multiple shift configurations)
# ---------------------------------------------------------------------------

def build_duty_for_block(instance, block, duty_id="?",
                         driver_id="?", vehicle_id="TBD"):
    """
    Try every legal shift configuration for the block (sorted shortest
    first) and return the first one that admits a meal break.

    Returns the duty dict on success, or None if NO configuration in the
    full enumeration permits a feasible break (in which case the caller
    should split the block).
    """
    travel = instance.travel
    params = instance.params
    trips  = instance.trips

    first = trips[block[0]]
    last  = trips[block[-1]]
    last_end_real = instance.trip_end_min(last)

    nat_start, nat_end = natural_window(instance, block)
    shift_min = params["shift_min_hours"] * 60
    shift_max = params["shift_max_hours"] * 60

    for shift_start, shift_end in generate_shift_configs(
            nat_start, nat_end, shift_min, shift_max):

        # The outbound deadhead must arrive at the first terminal in time.
        out_dur = travel.minutes("D", first["origin"], shift_start)
        if shift_start + out_dur > first["departure_min"]:
            continue

        # Find a consistent back-deadhead that lands exactly on shift_end.
        bd = back_deadhead_landing_at(travel, last["destination"],
                                      last_end_real, shift_end)
        if bd is None:
            continue
        back_s, back_d = bd

        # Make sure the chosen back_s really is >= the end of the last trip.
        if back_s < last_end_real:
            continue

        # Build activities for this configuration.
        activities = build_activity_list_no_break(
            instance, block, shift_start, shift_end, back_s, back_d
        )

        # Try to place the break.
        placed = insert_break(activities, shift_start, shift_end, params)
        if placed is None:
            continue

        new_activities, b_start, b_end, b_loc = placed
        return build_duty(
            duty_id=duty_id,
            driver_id=driver_id,
            vehicle_id=vehicle_id,
            shift_start_min=shift_start,
            shift_end_min=shift_end,
            break_start_min=b_start,
            break_end_min=b_end,
            break_location=b_loc,
            activities=new_activities,
        )

    return None  # No configuration worked - caller should split the block.


# ---------------------------------------------------------------------------
# Split a block at its longest inter-trip gap
# ---------------------------------------------------------------------------

def split_block_at_longest_gap(instance, block):
    """
    Cut the block in two at the inter-trip gap that has the most idle
    minutes between consecutive trips.  This usually puts the largest
    "natural slack" near the cut, which gives both halves the best
    chance of admitting a break.

    Returns [left_block, right_block] (each a list of trip indices), or
    [block] if the block has fewer than two trips (cannot be split).
    """
    if len(block) < 2:
        return [block]

    trips = instance.trips
    best_idx = 0
    best_gap = -1
    for i in range(len(block) - 1):
        gap = trips[block[i + 1]]["departure_min"] - instance.trip_end_min(trips[block[i]])
        if gap > best_gap:
            best_gap = gap
            best_idx = i

    cut = best_idx + 1
    return [block[:cut], block[cut:]]


# ---------------------------------------------------------------------------
# Vehicle packing
# ---------------------------------------------------------------------------

def assign_vehicles(duties):
    """
    Greedy interval-coloring of the duty time windows.

    Two duties can share a vehicle iff their shifts do not overlap (the
    vehicle is back at the depot between them).  This is the classic
    "minimum meeting rooms" problem and the earliest-available-room
    greedy is optimal for it.

    Sort duties by shift_start_min; for each duty, reuse the vehicle
    whose previous duty ended LATEST among those that ended no later
    than this duty's start.  If no vehicle is free, allocate a fresh one.
    """
    ordered = sorted(duties, key=lambda d: d["shift_start_min"])
    vehicles = []   # each entry: [last_end_min, vehicle_id]

    for duty in ordered:
        chosen = None
        best_end = -1
        for k, (end_time, _vid) in enumerate(vehicles):
            if end_time <= duty["shift_start_min"] and end_time > best_end:
                chosen   = k
                best_end = end_time

        if chosen is None:
            vid = f"v{len(vehicles) + 1}"
            vehicles.append([duty["shift_end_min"], vid])
        else:
            vid = vehicles[chosen][1]
            vehicles[chosen][0] = duty["shift_end_min"]

        duty["vehicle_id"] = vid

    return duties


# ---------------------------------------------------------------------------
# Top-level entry point
# ---------------------------------------------------------------------------

def solve_csp(instance, blocks):
    """
    Build one duty per block (splitting blocks recursively if they
    cannot fit a meal break), then pack the duties onto vehicles.

    Returns the final list of duty dicts ready for the solution JSON.
    """
    duties = []
    # Work through the blocks like a queue so we can prepend new sub-blocks
    # when a split happens.
    todo = [list(b) for b in blocks]
    safety_counter = 0

    while todo:
        # Safety: never loop forever even if a degenerate input shows up.
        safety_counter += 1
        if safety_counter > 10 * len(instance.trips):
            raise RuntimeError("CSP did not converge - too many splits")

        block = todo.pop(0)
        duty = build_duty_for_block(instance, block)
        if duty is not None:
            duties.append(duty)
            continue

        # Couldn't build the duty - split the block and retry.
        pieces = split_block_at_longest_gap(instance, block)
        if len(pieces) == 1:
            # Cannot split further (single trip).  This shouldn't happen
            # because a single trip's natural window is always small.
            raise ValueError(
                f"Block {block} is a single trip and still has no feasible "
                f"break.  Check the instance parameters."
            )
        # Prepend the new pieces so they are processed before the rest.
        todo = pieces + todo

    # Renumber duties in chronological order so duty_id / driver_id are tidy.
    duties.sort(key=lambda d: d["shift_start_min"])
    for k, duty in enumerate(duties, 1):
        duty["duty_id"]   = f"k{k}"
        duty["driver_id"] = f"d{k}"

    return assign_vehicles(duties)
