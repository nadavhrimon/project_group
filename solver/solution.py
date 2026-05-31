"""
solution.py
-----------
Helpers to build the solution JSON in the format the checker expects.

A solution file is:

    {
      "instance_id": "...",
      "duties": [ Duty, Duty, ... ]
    }

Each Duty is a dictionary with shift times, break info, and a list of
"activities" (deadhead / service / wait / break) in chronological order.
The checker is strict, so we generate each field carefully and run
check_solution.py on the result during development.
"""

import json


# ---------------------------------------------------------------------------
# Small activity-building helpers
# ---------------------------------------------------------------------------
#
# These return plain dicts shaped like the JSON the checker wants.  We use
# functions (not classes) because it keeps the code easy to read and the
# output is "just data".

def make_deadhead(frm, to, start_min, end_min):
    """Build a deadhead activity dict (depot <-> terminal move)."""
    return {
        "type": "deadhead",
        "from": frm,
        "to":   to,
        "start_min": start_min,
        "end_min":   end_min,
    }


def make_service(trip_id, start_min, end_min):
    """Build a service-trip activity dict (covers one timetable entry)."""
    return {
        "type": "service",
        "trip_id":   trip_id,
        "start_min": start_min,
        "end_min":   end_min,
    }


def make_wait(at, start_min, end_min):
    """Build a wait activity (idle at one location)."""
    return {
        "type": "wait",
        "at": at,
        "start_min": start_min,
        "end_min":   end_min,
    }


def make_break(at, start_min, end_min):
    """Build the mandatory meal-break activity."""
    return {
        "type": "break",
        "at": at,
        "start_min": start_min,
        "end_min":   end_min,
    }


# ---------------------------------------------------------------------------
# Duty builder
# ---------------------------------------------------------------------------

def build_duty(duty_id, driver_id, vehicle_id,
               shift_start_min, shift_end_min,
               break_start_min, break_end_min, break_location,
               activities):
    """
    Bundle all the duty-level fields into the dictionary the JSON schema
    expects.  We do almost no validation here on purpose - the official
    checker (check_solution.py) is what we run to validate.
    """
    return {
        "duty_id":         duty_id,
        "driver_id":       driver_id,
        "vehicle_id":      vehicle_id,
        "shift_start_min": shift_start_min,
        "shift_end_min":   shift_end_min,
        "break_start_min": break_start_min,
        "break_end_min":   break_end_min,
        "break_location":  break_location,
        "activities":      activities,
    }


# ---------------------------------------------------------------------------
# Write solution to disk
# ---------------------------------------------------------------------------

def write_solution(path, instance_id, duties):
    """
    Save the solution to a JSON file.  We use indent=2 so a human can
    open the file and read it.
    """
    payload = {
        "instance_id": instance_id,
        "duties":      duties,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
