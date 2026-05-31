"""
instance.py
-----------
Reads an instance JSON file from disk and gives the rest of the solver
a convenient way to access trips, parameters, and travel times.
The JSON format is described in section 3 of the assignment PDF.  We read
everything from the file rather than hard-coding any value, so the same
code will work on the hidden test instances the teacher will run later.
"""

import json


# ---------------------------------------------------------------------------
# Travel-time table
# ---------------------------------------------------------------------------

class TravelTable:
    """
    Look up the travel time of a leg, depending on when the trip starts.

    The instance file gives a list of "buckets" that partition the day,
    and for each bucket a list of travel times - one per leg
    (in the fixed order A-B, B-A, D-A, A-D, D-B, B-D, see assignment).

    Example:  table.minutes("D", "A", 350) returns the D->A travel time
    for a trip that DEPARTS at minute 350.

    The duration depends on the DEPARTURE time, not on the arrival time
    (this matches the way check_solution.py computes durations, which is
    important - if we disagree with the checker on durations, our solution
    will look infeasible).
    """

    # The legs must appear in this fixed order in the instance file.
    LEG_ORDER = ["A-B", "B-A", "D-A", "A-D", "D-B", "B-D"]

    def __init__(self, travel_spec):
        # travel_spec is the "travel_time" object from the instance JSON
        if travel_spec["legs"] != self.LEG_ORDER:
            raise ValueError(
                f"travel_time.legs must be exactly {self.LEG_ORDER}"
            )
        # Sort buckets by start so we can look them up sequentially.
        self.buckets = sorted(travel_spec["buckets"],
                              key=lambda b: b["from_min"])

    def minutes(self, frm, to, start_min):
        """
        Return how many minutes the leg `frm`->`to` takes when it
        begins at minute `start_min`.

        Raises ValueError if the leg is not tabulated or if start_min
        falls outside every bucket.
        """
        key = f"{frm}-{to}"
        if key not in self.LEG_ORDER:
            raise ValueError(f"leg {key} is not in the travel-time table")
        leg_index = self.LEG_ORDER.index(key)

        # Linear scan is fine - there are only a handful of buckets per day.
        for bucket in self.buckets:
            if bucket["from_min"] <= start_min < bucket["to_min"]:
                return int(bucket["minutes"][leg_index])

        raise ValueError(
            f"departure time {start_min} is outside the travel-time table"
        )


# ---------------------------------------------------------------------------
# Instance object
# ---------------------------------------------------------------------------

class Instance:
    """
    Holds everything we know about one scheduling problem:
        - the cost / shift / break parameters
        - the list of trips (each with origin, destination, departure_min)
        - the TravelTable
        - the instance_id (used when writing the solution file)

    The class is just a thin wrapper around the JSON; it does no solving.
    """

    def __init__(self, instance_id, parameters, trips, travel):
        self.instance_id = instance_id
        self.params = parameters
        # Trips are sorted by departure time once here, so every later
        # piece of code can rely on chronological order without re-sorting.
        self.trips = sorted(trips, key=lambda t: t["departure_min"])
        self.travel = travel

    # --- convenience helpers ------------------------------------------------

    @property
    def service_start(self):
        return self.params["service_start_min"]

    @property
    def service_end(self):
        return self.params["service_end_min"]

    def trip_duration(self, trip):
        """Travel time of a service trip departing at its scheduled time."""
        return self.travel.minutes(
            trip["origin"], trip["destination"], trip["departure_min"]
        )

    def trip_end_min(self, trip):
        """The minute the trip's bus actually arrives at its destination."""
        return trip["departure_min"] + self.trip_duration(trip)


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------

def load_instance(path):
    """
    Read an instance JSON from disk and build an Instance object.

    The "instance_id" is derived from the file name (e.g. small_01.json ->
    "small_01") because the instance JSON itself does not store an id.
    """
    with open(path, encoding="utf-8") as f:
        data = json.load(f)

    travel = TravelTable(data["travel_time"])

    # Derive the instance id from the filename so the solution can refer to it.
    import os
    instance_id = os.path.splitext(os.path.basename(path))[0]

    return Instance(
        instance_id=instance_id,
        parameters=data["parameters"],
        trips=data["trips"],
        travel=travel,
    )
