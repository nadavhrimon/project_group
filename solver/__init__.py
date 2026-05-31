"""
Solver package for the Shuttle-Bus Vehicle & Driver Scheduling project.

The solver is split into small modules so each piece is easy to read:

    instance.py   - load the input JSON and look up travel times
    solution.py   - build the output JSON in the required format
    vsp.py        - Stage A: decide which trips each vehicle performs
    csp.py        - Stage B: split each vehicle's day into driver duties
    main.py       - command-line entry point that wires everything together

The whole pipeline is: read instance -> VSP -> CSP -> write solution.
"""
