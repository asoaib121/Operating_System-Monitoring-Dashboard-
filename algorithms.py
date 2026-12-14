"""
algorithms.py  --  Operating System algorithms for the CSE 402 dashboard
=======================================================================

This module holds the *pure* algorithm logic used by the new "OS Algorithms"
tab. app.py collects the live data (from psutil / /proc) and calls the
functions here, so the algorithms themselves stay testable and independent
from Flask.

Groups
------
1. CPU Scheduling      : FCFS, SJF, Priority (non-preemptive), Round Robin
2. Memory Allocation   : First Fit, Best Fit, Worst Fit
3. Page Replacement    : FIFO, LRU
4. Synchronization     : threading.Lock + threading.Semaphore helpers

Conventions used by the CPU schedulers
--------------------------------------
Each process is a dict::

    {"pid": int, "name": str, "burst": float, "priority": int}

* ``burst``    -- CPU time the process has already used (seconds). It is the
                  "job length" handed to the simulator.
* ``priority`` -- the Linux nice value. In Linux a *lower* nice value means a
                  *higher* priority (-20 runs first ... 19 runs last), so the
                  priority scheduler sorts ascending by this number.

Because the dashboard only sees a snapshot of the process table, every
process is assumed to have arrived at time 0.
"""

import threading
from contextlib import contextmanager


# ===========================================================================
# 1. CPU SCHEDULING
# ===========================================================================

def _summarize(algo, quantum, processes, slices):
    """Turn an execution trace into the result structure.

    ``slices`` is a list of ``(process, start, end)`` tuples in execution
    order (a process can appear more than once under Round Robin).

    Derived values (arrival time = 0 for every process, so):
        turnaround = completion - arrival = completion
        waiting    = turnaround - burst
    """
    completion = {}   # pid -> last finish time
    first_start = {}  # pid -> first time it got the CPU
    for proc, start, end in slices:
        pid = proc["pid"]
        completion[pid] = max(completion.get(pid, 0.0), end)
        if pid not in first_start:
            first_start[pid] = start

    rows = []
    for proc in processes:
        pid = proc["pid"]
        fin = completion.get(pid, 0.0)
        turnaround = round(fin, 2)                       # arrival = 0
        waiting = round(turnaround - proc["burst"], 2)
        rows.append({
            "pid": pid,
            "name": proc["name"],
            "burst": round(proc["burst"], 2),
            "priority": proc["priority"],
            "start": round(first_start.get(pid, 0.0), 2),
            "completion": round(fin, 2),
            "waiting": waiting,
            "turnaround": turnaround,
        })

    count = len(rows) or 1
    total_waiting = round(sum(r["waiting"] for r in rows), 2)
    total_turnaround = round(sum(r["turnaround"] for r in rows), 2)

    gantt = [{"pid": p["pid"], "name": p["name"],
              "start": round(s, 2), "end": round(e, 2)}
             for p, s, e in slices]

    return {
        "algo": algo,
        "quantum": quantum,
        "rows": rows,
        "gantt": gantt,
        "total_waiting": total_waiting,
        "total_turnaround": total_turnaround,
        "avg_waiting": round(total_waiting / count, 2),
        "avg_turnaround": round(total_turnaround / count, 2),
    }


def fcfs(processes):
    """First Come First Served.

    Non-preemptive: the processes run one after another in the order they
    were given (here: already sorted by the caller). Waiting time grows with
    position, which is the classic FCFS convoy effect.
    """
    clock = 0.0
    slices = []
    for proc in processes:
        start = clock
        clock += proc["burst"]
        slices.append((proc, start, clock))
    return _summarize("fcfs", None, processes, slices)


def sjf(processes):
    """Shortest Job First (non-preemptive).

    Picks the process with the smallest burst time next. This gives the
    minimum average waiting time among the non-preemptive algorithms.
    """
    ordered = sorted(processes, key=lambda p: (p["burst"], p["pid"]))
    clock = 0.0
    slices = []
    for proc in ordered:
        start = clock
        clock += proc["burst"]
        slices.append((proc, start, clock))
    return _summarize("sjf", None, processes, slices)


def priority_scheduling(processes):
    """Priority scheduling (non-preemptive).

    ``priority`` is the Linux nice value, so the smallest number is the most
    important process and runs first. Ties are broken by PID.
    """
    ordered = sorted(processes, key=lambda p: (p["priority"], p["pid"]))
    clock = 0.0
    slices = []
    for proc in ordered:
        start = clock
        clock += proc["burst"]
        slices.append((proc, start, clock))
    return _summarize("priority", None, processes, slices)


def round_robin(processes, quantum):
    """Round Robin (preemptive) with a configurable time quantum.

    Each process runs for at most ``quantum`` and, if it still needs the CPU,
    goes to the back of the ready queue. A smaller quantum feels fairer but
    causes more context switches (visible as more slices on the Gantt chart).
    """
    quantum = float(quantum)
    if quantum <= 0:
        quantum = 1.0

    by_pid = {p["pid"]: p for p in processes}
    remaining = {p["pid"]: float(p["burst"]) for p in processes}
    queue = [p["pid"] for p in processes]

    clock = 0.0
    slices = []
    # Guard against a run-away loop if every burst is zero.
    while queue and clock < 1e7:
        pid = queue.pop(0)
        run = min(quantum, remaining[pid])
        start = clock
        clock += run
        remaining[pid] = round(remaining[pid] - run, 9)
        slices.append((by_pid[pid], start, clock))
        if remaining[pid] > 1e-9:      # still needs the CPU -> re-queue
            queue.append(pid)

    return _summarize("rr", quantum, processes, slices)


def schedule(processes, algo, quantum=2.0):
    """Dispatcher: run one named scheduling algorithm."""
    algo = (algo or "fcfs").lower()
    if algo == "sjf":
        return sjf(processes)
    if algo == "priority":
        return priority_scheduling(processes)
    if algo == "rr":
        return round_robin(processes, quantum)
    return fcfs(processes)


def compare_scheduling(processes, quantum=2.0):
    """Run all four schedulers on the same process set and compare averages."""
    comparison = []
    for name in ("fcfs", "sjf", "priority", "rr"):
        res = schedule(processes, name, quantum)
        comparison.append({
            "algo": name,
            "avg_waiting": res["avg_waiting"],
            "avg_turnaround": res["avg_turnaround"],
            "total_waiting": res["total_waiting"],
            "total_turnaround": res["total_turnaround"],
        })
    return comparison


# ===========================================================================
# 2. MEMORY ALLOCATION (contiguous, fixed partitions)
# ===========================================================================

# Each memory block can hold at most ONE process (the fixed-partition model),
# so a process either fits into a free block or stays unallocated. The unused
# space left inside a used block is its *internal fragmentation*.

def _first_fit(blocks, size):
    """First block that is free and large enough."""
    for i, block in enumerate(blocks):
        if block["pid"] is None and block["size"] >= size:
            return i
    return None


def _best_fit(blocks, size):
    """Smallest free block that is still large enough (tightest fit)."""
    best = None
    for i, block in enumerate(blocks):
        if block["pid"] is None and block["size"] >= size:
            if best is None or block["size"] < blocks[best]["size"]:
                best = i
    return best


def _worst_fit(blocks, size):
    """Largest free block (leaves the biggest leftover hole)."""
    worst = None
    for i, block in enumerate(blocks):
        if block["pid"] is None and block["size"] >= size:
            if worst is None or block["size"] > blocks[worst]["size"]:
                worst = i
    return worst


def _allocate(blocks_sizes, processes, choose):
    """Shared driver for the three placement strategies.

    ``choose(blocks, size)`` returns the index of the block to use, or None.
    """
    blocks = [{"index": i, "size": size, "used": 0, "pid": None, "name": None}
              for i, size in enumerate(blocks_sizes)]

    allocations = []
    unallocated = []

    for proc in processes:
        size = proc["size"]
        idx = choose(blocks, size)
        if idx is None:
            unallocated.append({"pid": proc["pid"], "name": proc["name"], "size": size})
            continue
        blocks[idx]["used"] = size
        blocks[idx]["pid"] = proc["pid"]
        blocks[idx]["name"] = proc["name"]
        allocations.append({
            "pid": proc["pid"], "name": proc["name"], "size": size,
            "block_index": idx, "block_size": blocks[idx]["size"],
        })

    total_internal = 0     # wasted space inside used blocks
    total_free = 0         # whole blocks still empty
    for block in blocks:
        if block["pid"] is not None:
            block["internal_frag"] = block["size"] - block["used"]
            total_internal += block["internal_frag"]
        else:
            block["internal_frag"] = 0
            total_free += block["size"]

    total_block = sum(blocks_sizes) or 1

    return {
        "blocks": blocks,
        "allocations": allocations,
        "unallocated": unallocated,
        "total_internal_frag": total_internal,
        "total_free": total_free,
        "total_block": total_block,
        "used_by_processes": total_block - total_internal - total_free,
        "utilization": round((total_block - total_internal - total_free) / total_block * 100, 1),
    }


def allocate(blocks_sizes, processes, algo="first"):
    """Run one memory-allocation strategy and tag the result with its name."""
    algo = (algo or "first").lower()
    if algo == "best":
        choose = _best_fit
    elif algo == "worst":
        choose = _worst_fit
    else:
        algo, choose = "first", _first_fit
    result = _allocate(blocks_sizes, processes, choose)
    result["algo"] = algo
    return result


def compare_allocation(blocks_sizes, processes):
    """Compare the three placement strategies on the same input."""
    comparison = []
    for name in ("first", "best", "worst"):
        res = allocate(blocks_sizes, processes, name)
        comparison.append({
            "algo": name,
            "placed": len(res["allocations"]),
            "unallocated": len(res["unallocated"]),
            "total_internal_frag": res["total_internal_frag"],
            "utilization": res["utilization"],
        })
    return comparison


# ===========================================================================
# 3. PAGE REPLACEMENT
# ===========================================================================

def page_replace(algo, reference, frames):
    """Simulate FIFO or LRU page replacement.

    ``reference`` is the reference string (list of page numbers) and
    ``frames`` is the number of physical frames available.

    ``live`` always holds the pages currently in memory, ordered from the one
    that will be evicted first to the one evicted last:

    * FIFO -> oldest loaded page is first,
    * LRU  -> least recently used page is first.

    On a hit LRU moves the page to the end (it just became the most recently
    used); on a hit FIFO leaves the order untouched.
    """
    algo = "lru" if (algo or "").lower() == "lru" else "fifo"
    frames = max(1, int(frames))

    live = []          # pages in memory, eviction candidate first
    steps = []
    faults = 0

    for page in reference:
        evicted = None
        if page in live:
            fault = False
            if algo == "lru":
                live.remove(page)
                live.append(page)      # most recently used now
        else:
            fault = True
            faults += 1
            if len(live) < frames:
                live.append(page)
            else:
                evicted = live.pop(0)  # FIFO: oldest | LRU: least recently used
                live.append(page)

        display = live + [-1] * (frames - len(live))
        steps.append({"ref": page, "frames": display,
                      "fault": fault, "evicted": evicted})

    hits = len(reference) - faults
    return {
        "algo": algo,
        "frames": frames,
        "reference": list(reference),
        "steps": steps,
        "faults": faults,
        "hits": hits,
        "hit_ratio": round(hits / len(reference), 3) if reference else 0.0,
        "fault_rate": round(faults / len(reference), 3) if reference else 0.0,
    }


def compare_page_replacement(reference, frames):
    """FIFO vs LRU on the same reference string / frame count."""
    fifo_res = page_replace("fifo", reference, frames)
    lru_res = page_replace("lru", reference, frames)
    return [
        {"algo": "fifo", "faults": fifo_res["faults"], "hits": fifo_res["hits"],
         "fault_rate": fifo_res["fault_rate"]},
        {"algo": "lru", "faults": lru_res["faults"], "hits": lru_res["hits"],
         "fault_rate": lru_res["fault_rate"]},
    ]


# ===========================================================================
# 4. SYNCHRONIZATION  (threading.Lock + threading.Semaphore)
# ===========================================================================
#
# The Flask server is threaded, so several requests run at the same time.
# Two problems can appear:
#   * dashboard.log is written from more than one thread  -> LOG_LOCK
#   * the shared metric caches (_process_cache, the "previous counter" used
#     to compute network / disk / ctxt rates) are read+written by many
#     requests at once                                -> METRICS_LOCK
# A semaphore limits how many *heavy* requests (the process-list scan) run
# concurrently, so a burst of requests cannot exhaust the machine.

LOG_LOCK = threading.Lock()        # protects writes to dashboard.log
METRICS_LOCK = threading.Lock()    # protects the shared metric caches

# Count how often each lock was acquired (shown on the dashboard).
_lock_counters = {"log_lock": 0, "metrics_lock": 0}


class HeavySemaphore:
    """A counting semaphore plus bookkeeping for the dashboard.

    The underlying ``threading.Semaphore`` enforces the limit; the extra
    counters just let the UI display how many heavy requests are running.
    """

    def __init__(self, limit, name, protects):
        self._sem = threading.Semaphore(limit)
        self._limit = limit
        self._name = name
        self._protects = protects
        self._in_use = 0
        self._total = 0
        self._guard = threading.Lock()   # protects the three counters above

    @contextmanager
    def acquire(self):
        """Block until a slot is free, run the body, then release the slot."""
        self._sem.acquire()
        with self._guard:
            self._in_use += 1
            self._total += 1
        try:
            yield
        finally:
            with self._guard:
                self._in_use -= 1
            self._sem.release()

    def status(self):
        with self._guard:
            return {
                "name": self._name,
                "protects": self._protects,
                "limit": self._limit,
                "in_use": self._in_use,
                "available": self._limit - self._in_use,
                "total_acquisitions": self._total,
            }


# At most 3 process-list scans may run at the same time.
HEAVY_SEMAPHORE = HeavySemaphore(3, "HEAVY_SEMAPHORE",
                                 "concurrent heavy requests (process list)")


@contextmanager
def log_lock():
    """Serialize writes to dashboard.log and count the acquisitions."""
    with LOG_LOCK:
        _lock_counters["log_lock"] += 1
        yield


@contextmanager
def metrics_lock():
    """Serialize access to the shared metric caches."""
    with METRICS_LOCK:
        _lock_counters["metrics_lock"] += 1
        yield


def heavy_semaphore():
    """Return the shared heavy-request semaphore."""
    return HEAVY_SEMAPHORE


def sync_status():
    """Snapshot of the locks / semaphore for the dashboard's Sync panel."""
    return {
        "locks": [
            {"name": "LOG_LOCK", "protects": "writes to dashboard.log",
             "locked": LOG_LOCK.locked(),
             "acquisitions": _lock_counters["log_lock"]},
            {"name": "METRICS_LOCK",
             "protects": "shared metric caches (_process_cache, net/disk/ctxt deltas)",
             "locked": METRICS_LOCK.locked(),
             "acquisitions": _lock_counters["metrics_lock"]},
        ],
        "semaphore": HEAVY_SEMAPHORE.status(),
    }
