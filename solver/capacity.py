"""
capacity.py
-----------
Repair terminal-capacity violations in a finished duty list.

The assignment limits how many vehicles may dwell at one terminal at
the same time (parameter `terminal_capacity`).  The depot has unlimited
capacity, so the cheap repair when a terminal is too crowded is to
"kick out" one of the dwelling vehicles to the depot during that
interval:

        ... wait at A ...
becomes
        ... deadhead A->D, wait at D, deadhead D->A ...

We do this as a post-processing step after the CSP has built every
duty.  Running the same sweep-line algorithm that check_solution.py
uses, we find the FIRST moment where the count exceeds the cap.  We
then pick one of the dwelling activities to reroute to the depot, and
repeat until the timeline is clean.

The repair is exact (it only fires when there really is a violation),
so on instances with a generous cap (10 in all released instances)
nothing changes.  On tighter / hidden instances the repair kicks in
automatically.
"""

from collections import defaultdict

from .solution import make_deadhead, make_wait, make_break


# ---------------------------------------------------------------------------
# Sweep-line over a single terminal's dwell intervals
# ---------------------------------------------------------------------------

def find_first_violation(duties, terminal, capacity):
    """
    Scan all wait and break activities at `terminal` in chronological
    order.  Return a tuple (time, dwelling) where `time` is the minute
    at which the capacity was first exceeded and `dwelling` is the list
    of (duty_index, activity_index) pairs that were inside the terminal
    at that moment.

    Returns None if no violation is found.

    We use the SAME tie-breaking rule as check_solution.py: at a given
    minute, ends are processed before starts (a vehicle leaving and a
    new one arriving at the same minute does not count as a +2).
    """
    events = []
    for di, duty in enumerate(duties):
        for ai, act in enumerate(duty["activities"]):
            if act["type"] not in ("wait", "break"):
                continue
            if act.get("at") != terminal:
                continue
            if act["end_min"] <= act["start_min"]:
                continue
            events.append((act["start_min"], +1, di, ai))
            events.append((act["end_min"],   -1, di, ai))

    # Sort: at the same minute, "-1" (an end) comes before "+1" (a start).
    events.sort(key=lambda e: (e[0], e[1]))

    current = set()
    for time, delta, di, ai in events:
        if delta == +1:
            current.add((di, ai))
        else:
            current.discard((di, ai))
        if len(current) > capacity:
            return time, sorted(current)

    return None


# ---------------------------------------------------------------------------
# Rerouting a single dwell to the depot
# ---------------------------------------------------------------------------

def find_back_deadhead(travel, frm, to, end_time, earliest_start):
    """
    Find (s, d) such that
        s >= earliest_start,
        d == travel(frm -> to) departing at s,
        s + d == end_time.

    Used to compute the inbound depot-to-terminal deadhead that must
    land exactly at the moment the original wait ended.  Returns None
    if no consistent start time exists.
    """
    # Fast path: assume both ends are in the same travel-time bucket.
    d_guess = travel.minutes(frm, to, end_time)
    s_guess = end_time - d_guess
    if s_guess >= earliest_start:
        d_check = travel.minutes(frm, to, s_guess)
        if s_guess + d_check == end_time:
            return s_guess, d_check

    # Fallback: short linear scan.
    for s in range(max(earliest_start, end_time - 90), end_time + 1):
        d = travel.minutes(frm, to, s)
        if s + d == end_time:
            return s, d
    return None


def reroute_dwell_to_depot(instance, duty, act_idx, terminal):
    """
    Try to replace duty.activities[act_idx] (a wait or break at
    `terminal`) with the sequence
            deadhead T->D, original-kind at D, deadhead D->T

    so the vehicle spends its idle time at the depot instead of taking
    up a terminal slot.

    Returns True if the rewrite succeeded.  Returns False (and leaves
    the duty untouched) if there isn't enough time in the activity to
    fit both deadheads AND a non-zero stay at the depot, or if it's a
    break that would shrink below the required break length.
    """
    travel = instance.travel
    params = instance.params

    act = duty["activities"][act_idx]
    s = act["start_min"]
    e = act["end_min"]

    out_dur = travel.minutes(terminal, "D", s)
    arr_at_depot = s + out_dur
    if arr_at_depot >= e:
        return False  # not even time to drive there

    back = find_back_deadhead(travel, "D", terminal, e, arr_at_depot)
    if back is None:
        return False
    leave_depot, in_dur = back
    if leave_depot <= arr_at_depot:
        return False  # zero or negative depot stay

    # If the rerouted activity is a break, its time at the depot must
    # still be at least break_length_hours * 60.
    if act["type"] == "break":
        required = params["break_length_hours"] * 60
        if (leave_depot - arr_at_depot) < required:
            return False

    # Build the replacement sequence.
    out_dh   = make_deadhead(terminal, "D", s, arr_at_depot)
    in_dh    = make_deadhead("D", terminal, leave_depot, e)
    if act["type"] == "wait":
        middle = make_wait("D", arr_at_depot, leave_depot)
    else:  # break
        middle = make_break("D", arr_at_depot, leave_depot)

    duty["activities"] = (
        duty["activities"][:act_idx]
        + [out_dh, middle, in_dh]
        + duty["activities"][act_idx + 1:]
    )

    # If we rerouted the break, the duty-level break fields move with it.
    if act["type"] == "break":
        duty["break_start_min"] = arr_at_depot
        duty["break_end_min"]   = leave_depot
        duty["break_location"]  = "D"

    return True


# ---------------------------------------------------------------------------
# Adjustments to indexes after rewriting one activity into three
# ---------------------------------------------------------------------------
#
# When we replace duty.activities[ai] by 3 new entries, every later
# (di, ai) in our dwelling list shifts.  But because we re-run the
# sweep from scratch on every iteration we never reuse those indices,
# so we don't need an explicit shift step here.

# ---------------------------------------------------------------------------
# Top-level repair routine
# ---------------------------------------------------------------------------

def repair_terminal_capacity(instance, duties):
    """
    Run the sweep repeatedly until both terminals are within capacity.

    Strategy on each iteration:
        1. Find the first capacity violation at A or B.
        2. Among the duties currently dwelling there, prefer to reroute
           the one whose dwell activity is the LONGEST (most slack for
           depot-detour deadheads, and biggest reduction in terminal
           pressure).
        3. If that reroute fails (e.g. the activity is too short to fit
           two deadheads), try the next-longest, and so on.
        4. If no dwell can be rerouted, raise so we notice and can
           debug.  In practice this only happens on extremely tight
           inputs.

    The function returns the (possibly modified) duty list and a small
    statistics dict for the report.
    """
    cap = instance.params["terminal_capacity"]
    stats = {"reroutes": 0}

    safety_iterations = 0
    while True:
        safety_iterations += 1
        if safety_iterations > 1000:
            raise RuntimeError("Capacity repair did not converge")

        # Find earliest violation across BOTH terminals.
        first_violation = None
        for terminal in ("A", "B"):
            v = find_first_violation(duties, terminal, cap)
            if v is None:
                continue
            time, dwellers = v
            if first_violation is None or time < first_violation[0]:
                first_violation = (time, dwellers, terminal)

        if first_violation is None:
            break  # both terminals clean

        time, dwellers, terminal = first_violation

        # Sort dwellers by current dwell length (longest first).
        def dwell_len(pair):
            di, ai = pair
            act = duties[di]["activities"][ai]
            return act["end_min"] - act["start_min"]

        candidates = sorted(dwellers, key=dwell_len, reverse=True)

        rerouted = False
        for di, ai in candidates:
            if reroute_dwell_to_depot(instance, duties[di], ai, terminal):
                stats["reroutes"] += 1
                rerouted = True
                break

        if not rerouted:
            raise ValueError(
                f"Capacity violation at terminal {terminal} at minute "
                f"{time} cannot be repaired - none of the dwelling "
                f"activities had enough slack for a depot detour"
            )

    return duties, stats
