#!/usr/bin/env python3
"""
Linux System Monitoring Dashboard  --  CSE 402 Operating System Lab
===================================================================

A small Flask + psutil dashboard that shows live metrics of the Linux
machine it runs on and lets you stop processes.

Every number shown comes from a Linux kernel interface. The comment above
each function says exactly where the value is read from, so the code is
easy to explain in a viva:

    /proc/stat          -> CPU usage, per-core usage
    /proc/meminfo       -> memory and swap
    /proc/net/dev       -> network traffic counters
    /proc/loadavg       -> 1 / 5 / 15 minute load average
    /proc/<pid>/        -> per process info (name, state, cpu, memory)
    /etc/os-release     -> Ubuntu version string
    statvfs (via psutil) -> disk usage per mount point

Run:
    python3 app.py              # LOCAL mode -> binds 127.0.0.1:5000
    python3 app.py --vm         # VM mode    -> binds 0.0.0.0:5000
    python3 app.py --host X --port Y
    DASHBOARD_HOST / DASHBOARD_PORT environment variables are also honoured.
"""

import argparse
import logging
import os
import platform
import socket
import subprocess
import time

import psutil
from flask import Flask, jsonify, render_template, request

# OS algorithm implementations (pure functions) live in algorithms.py.
import algorithms

# ---------------------------------------------------------------------------
# Configuration - all tunable values are here at the top.
# ---------------------------------------------------------------------------

# Alert thresholds (percent). The UI reads these from /api/stats.
LIMITS = {
    "cpu": 90,
    "memory": 85,
    "disk": 80,
}

# Alerts are written here, at most once per minute for each alert type.
LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard.log")

# How many samples the browser keeps for the chart (60 * 2s = 2 minutes).
TOP_PROCESSES = 10

app = Flask(__name__)

# Set up file logging for alerts and kill actions.
logging.basicConfig(
    filename=LOG_FILE,
    level=logging.INFO,
    format="%(asctime)s  %(levelname)s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("dashboard")


# ---------------------------------------------------------------------------
# Startup / cached values
# ---------------------------------------------------------------------------

# psutil.Process objects are cached between requests so that cpu_percent()
# can compute real values instead of returning 0.0 on every call.
_process_cache = {}

# Previous network counters, used to compute speed as a difference / time.
_net_prev = None
_net_prev_time = None

# Previous disk I/O counters (/proc/diskstats), same idea as the network ones.
_diskio_prev = None
_diskio_prev_time = None

# Previous ctxt/intr counters from /proc/stat, used for the per-second rate.
_stat_prev = None
_stat_prev_time = None

# Remembers the last time each alert type was written to the log.
_last_alert_time = {}

# Virtualisation type, detected once at startup (see detect_environment).
_environment = None


def detect_environment():
    """Detect if we run on physical hardware or inside a VM/container.

    Uses `systemd-detect-virt` (systemd). Cached at startup so we do not
    spawn a process on every request.
    """
    try:
        result = subprocess.run(
            ["systemd-detect-virt"],
            capture_output=True,
            text=True,
            timeout=2,  # never let detection block startup
        )
        virt = (result.stdout or "").strip()
        # returncode 0 + a name (not "none") means we are virtualised.
        if result.returncode == 0 and virt and virt != "none":
            return virt
    except FileNotFoundError:
        # systemd-detect-virt is missing: fall back to "physical".
        pass
    except subprocess.TimeoutExpired:
        log.warning("systemd-detect-virt timed out")
    except Exception as exc:  # never crash on detection
        log.warning("systemd-detect-virt failed: %s", exc)
    return "physical"


def read_os_release():
    """Return the distro name from /etc/os-release (PRETTY_NAME)."""
    try:
        with open("/etc/os-release", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("PRETTY_NAME="):
                    # strip KEY=, quotes and trailing newline
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    # Fallback when /etc/os-release is not available (e.g. testing off Linux).
    return platform.platform()


def read_cpu_model():
    """Return the CPU model name from /proc/cpuinfo ("model name")."""
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "Unknown CPU"


def get_ipv4_addresses():
    """List the guest's IPv4 addresses (used in VM mode startup message)."""
    addresses = []
    try:
        for iface, addrs in psutil.net_if_addrs().items():
            for addr in addrs:
                if addr.family == socket.AF_INET:
                    addresses.append((iface, addr.address))
    except Exception:
        pass
    return addresses


# ---------------------------------------------------------------------------
# Metric collectors
# ---------------------------------------------------------------------------

def collect_cpu():
    """CPU usage from /proc/stat, plus per-core usage and time breakdown.

    psutil.cpu_percent(interval=None) compares against the previous call,
    so calls are spread across requests (2 s apart in the browser).
    """
    per_core = psutil.cpu_percent(interval=None, percpu=True)
    total = psutil.cpu_percent(interval=None)
    # cpu_count(logical=True) is the number of logical cores.
    cores = psutil.cpu_count(logical=True) or 1
    try:
        load1, load5, load15 = psutil.getloadavg()  # /proc/loadavg
    except (OSError, AttributeError):
        load1 = load5 = load15 = 0.0

    # /proc/stat "cpu" line: how much time the CPU spent in each mode.
    # cpu_times_percent gives the percentages since the previous call.
    breakdown = {}
    try:
        times = psutil.cpu_times_percent(interval=None)._asdict()
        for key in ("user", "nice", "system", "idle", "iowait", "irq", "softirq", "steal"):
            if times.get(key) is not None:
                breakdown[key] = round(times[key], 1)
    except Exception:
        breakdown = {}

    return {
        "percent": round(total, 1),
        "per_core": [round(value, 1) for value in per_core],
        "count": cores,
        "model": read_cpu_model(),
        "load_avg": [round(load1, 2), round(load5, 2), round(load15, 2)],
        "times": breakdown,
        "freq": collect_cpu_freq(),
    }


def collect_cpu_freq():
    """Current CPU clock in MHz (cpufreq, via psutil.cpu_freq).

    Not available in many VMs, so this can return None.
    """
    try:
        freq = psutil.cpu_freq()
    except Exception:
        freq = None
    if not freq:
        return None
    return {
        "current": round(freq.current),
        "min": round(freq.min) if freq.min else 0,
        "max": round(freq.max) if freq.max else 0,
    }


def collect_memory():
    """Memory and swap from /proc/meminfo (psutil reads this file)."""
    mem = psutil.virtual_memory()
    swap = psutil.swap_memory()
    return {
        "total": mem.total,
        "used": mem.used,
        "available": mem.available,
        "percent": round(mem.percent, 1),
        "swap_total": swap.total,
        "swap_used": swap.used,
        "swap_percent": round(swap.percent, 1),
    }


def collect_disks():
    """Disk usage per real partition (statvfs via psutil.disk_usage).

    Ubuntu creates a lot of snap/loop mounts; those are filtered out so the
    table stays readable.
    """
    skip_fs = {"squashfs", "tmpfs", "devtmpfs", "overlay"}
    skip_paths = ("/snap", "/boot/efi", "/var/lib/snapd")

    disks = []
    for part in psutil.disk_partitions(all=False):
        if part.fstype in skip_fs:
            continue
        if part.mountpoint.startswith(skip_paths):
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)  # statvfs()
        except (PermissionError, OSError):
            continue
        disks.append({
            "mount": part.mountpoint,
            "device": part.device,
            "fstype": part.fstype,
            "used": usage.used,
            "total": usage.total,
            "percent": round(usage.percent, 1),
        })
    return disks


def collect_network():
    """Network speed from /proc/net/dev, plus established TCP connections.

    Speed is the difference between two psutil.net_io_counters() reads
    divided by the elapsed time (bytes per second).
    """
    global _net_prev, _net_prev_time

    counters = psutil.net_io_counters()
    now = time.time()

    # METRICS_LOCK guards the shared "previous counter" state so two threads
    # polling at the same time cannot corrupt each other's rate calculation.
    with algorithms.metrics_lock():
        if _net_prev is None:
            down = up = 0.0
        else:
            elapsed = max(now - _net_prev_time, 0.001)
            down = (counters.bytes_recv - _net_prev.bytes_recv) / elapsed
            up = (counters.bytes_sent - _net_prev.bytes_sent) / elapsed

        _net_prev = counters
        _net_prev_time = now

    # Count TCP connections in the ESTABLISHED state.
    established = 0
    try:
        for conn in psutil.net_connections(kind="tcp"):
            if conn.status == "ESTABLISHED":
                established += 1
    except (psutil.AccessDenied, PermissionError):
        # Reading other users' sockets needs root; report what we can.
        established = -1
    except Exception:
        established = -1

    return {
        "download": round(max(down, 0.0), 1),
        "upload": round(max(up, 0.0), 1),
        "total_sent": counters.bytes_sent,
        "total_recv": counters.bytes_recv,
        "established": established,
    }


def collect_disk_io():
    """Disk read/write speed from /proc/diskstats (via psutil.disk_io_counters).

    Speed is the difference between two reads divided by the elapsed time.
    """
    global _diskio_prev, _diskio_prev_time

    try:
        counters = psutil.disk_io_counters()
    except Exception:
        counters = None

    if counters is None:
        return {"available": False, "read": 0.0, "write": 0.0,
                "total_read": 0, "total_write": 0}

    now = time.time()
    # METRICS_LOCK guards the shared previous disk-I/O counters.
    with algorithms.metrics_lock():
        if _diskio_prev is None:
            read = write = 0.0
        else:
            elapsed = max(now - _diskio_prev_time, 0.001)
            read = (counters.read_bytes - _diskio_prev.read_bytes) / elapsed
            write = (counters.write_bytes - _diskio_prev.write_bytes) / elapsed

        _diskio_prev = counters
        _diskio_prev_time = now

    return {
        "available": True,
        "read": round(max(read, 0.0), 1),
        "write": round(max(write, 0.0), 1),
        "total_read": counters.read_bytes,
        "total_write": counters.write_bytes,
    }


def collect_system_activity():
    """Context switches and interrupts from /proc/stat.

    /proc/stat contains accumulated counters on the "ctxt" line (context
    switches) and the "intr" line (interrupts). We report the totals and the
    rate per second since the previous call.
    """
    global _stat_prev, _stat_prev_time

    ctxt = 0
    intr = 0
    try:
        with open("/proc/stat", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("ctxt "):
                    ctxt = int(line.split()[1])
                elif line.startswith("intr "):
                    intr = int(line.split()[1])
    except OSError:
        # /proc/stat is missing (non-Linux): report zeros.
        return {"context_switches": 0, "interrupts": 0,
                "ctxt_rate": 0.0, "intr_rate": 0.0}

    now = time.time()
    # METRICS_LOCK guards the shared previous ctxt/intr counters.
    with algorithms.metrics_lock():
        if _stat_prev is None:
            ctxt_rate = intr_rate = 0.0
        else:
            elapsed = max(now - _stat_prev_time, 0.001)
            ctxt_rate = (ctxt - _stat_prev[0]) / elapsed
            intr_rate = (intr - _stat_prev[1]) / elapsed

        _stat_prev = (ctxt, intr)
        _stat_prev_time = now

    return {
        "context_switches": ctxt,
        "interrupts": intr,
        "ctxt_rate": round(max(ctxt_rate, 0.0), 0),
        "intr_rate": round(max(intr_rate, 0.0), 0),
    }


def collect_users():
    """Logged-in users from utmp (via psutil.users)."""
    try:
        sessions = psutil.users()
    except Exception:
        return {"count": 0, "sessions": []}

    result = []
    for user in sessions:
        result.append({
            "name": user.name,
            "terminal": user.terminal or "-",
            "host": user.host or "local",
            "started": int(user.started),
        })
    return {"count": len(result), "sessions": result}


def collect_processes(sort_key):
    """Top processes and per-state counts, read from /proc/<pid>/.

    Returns (top_list, total_count, state_counts, total_threads).
    """
    cpu_count = psutil.cpu_count(logical=True) or 1
    rows = []
    state_counts = {}
    total_threads = 0
    live_pids = set()

    for pid in psutil.pids():
        live_pids.add(pid)

        # METRICS_LOCK guards the shared process cache (read).
        with algorithms.metrics_lock():
            proc = _process_cache.get(pid)
        if proc is None:
            try:
                proc = psutil.Process(pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
            proc.cpu_percent(interval=None)  # first call primes the counter
            with algorithms.metrics_lock():
                _process_cache[pid] = proc

        try:
            # cpu_percent() is relative to one core, so divide by core count
            # to get a value in the 0-100 range of the whole CPU.
            cpu = proc.cpu_percent(interval=None) / cpu_count
            mem = proc.memory_percent()
            name = proc.name()
            status = proc.status()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            # Processes can vanish or deny access at any moment - skip them.
            continue

        try:
            user = proc.username()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            user = "?"

        # /proc/<pid>/status "Threads:" line - number of threads in the process.
        try:
            threads = proc.num_threads()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            threads = 0

        # /proc/<pid>/stat field 19 - the process nice value (scheduling
        # priority given to the CPU scheduler).
        try:
            nice = proc.nice()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, ValueError):
            nice = 0

        state_counts[status] = state_counts.get(status, 0) + 1
        total_threads += threads
        rows.append({
            "pid": pid,
            "name": name,
            "user": user,
            "status": status,
            "cpu": round(cpu, 1),
            "mem": round(mem, 1),
            "threads": threads,
            "nice": nice,
        })

    # Drop cached objects for processes that have exited.
    with algorithms.metrics_lock():
        for pid in list(_process_cache.keys()):
            if pid not in live_pids:
                del _process_cache[pid]

    if sort_key == "mem":
        rows.sort(key=lambda r: r["mem"], reverse=True)
    else:
        rows.sort(key=lambda r: r["cpu"], reverse=True)

    return rows[:TOP_PROCESSES], len(rows), state_counts, total_threads


# ---------------------------------------------------------------------------
# Inputs for the OS-algorithm APIs (live psutil / /proc data)
# ---------------------------------------------------------------------------

# Default page-reference string used by /api/pagereplace when none is given.
# This is the classic Silberschatz example: FIFO -> 15 faults, LRU -> 12.
DEFAULT_REFERENCE = [7, 0, 1, 2, 0, 3, 0, 4, 2, 3, 0, 3, 2, 1, 2, 0, 1, 7, 0, 1]


def collect_schedulable_processes(limit=10):
    """Top `limit` processes, shaped for the CPU-scheduling simulation.

    * ``burst``    = total CPU time used so far (user + system seconds), so a
                     CPU-hungry process is a "long job".
    * ``priority`` = the Linux nice value (-20 highest ... 19 lowest).
    """
    rows = []
    for pid in psutil.pids():
        try:
            proc = psutil.Process(pid)
            times = proc.cpu_times()
            burst = max(round(float(times.user) + float(times.system), 2), 0.1)
            name = proc.name()
            priority = proc.nice()
        except (psutil.NoSuchProcess, psutil.AccessDenied,
                psutil.ZombieProcess, ValueError):
            continue
        rows.append({"pid": pid, "name": name, "burst": burst,
                     "priority": priority})

    # Longest CPU time first, so FCFS shows the classic behaviour.
    rows.sort(key=lambda r: r["burst"], reverse=True)
    return rows[:limit]


def collect_memory_processes(limit=6):
    """Top `limit` memory processes; ``size`` is the RSS in MB (>= 1)."""
    rows = []
    for pid in psutil.pids():
        try:
            proc = psutil.Process(pid)
            rss = proc.memory_info().rss
            rows.append({"pid": pid, "name": proc.name(),
                         "size": max(round(rss / (1024 * 1024)), 1)})
        except (psutil.NoSuchProcess, psutil.AccessDenied,
                psutil.ZombieProcess):
            continue

    rows.sort(key=lambda r: r["size"], reverse=True)
    return rows[:limit]


def read_vmstat_pagefaults():
    """Real, cumulative page-fault counters from /proc/vmstat.

    ``pgfault`` counts all page faults, ``pgmajfault`` counts the "major"
    ones that needed disk I/O. Linux-only; returns available=False elsewhere.
    """
    data = {"available": False, "pgfault": None, "pgmajfault": None}
    try:
        with open("/proc/vmstat", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) == 2 and parts[0] in ("pgfault", "pgmajfault"):
                    data[parts[0]] = int(parts[1])
                    data["available"] = True
    except (OSError, ValueError):
        pass
    return data


def parse_int_list(text):
    """Parse a comma-separated list of positive integers ("" -> [])."""
    values = []
    if not text:
        return values
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            value = int(float(part))
        except ValueError:
            continue
        if value > 0:
            values.append(value)
    return values


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------

def write_alert_once(alert_type, message):
    """Append an alert to the log, at most once per minute per type."""
    now = time.time()
    # METRICS_LOCK guards the shared _last_alert_time dictionary.
    with algorithms.metrics_lock():
        last = _last_alert_time.get(alert_type, 0)
        if now - last < 60:
            return
        _last_alert_time[alert_type] = now
    # LOG_LOCK serialises writes to dashboard.log across the Flask threads.
    with algorithms.log_lock():
        log.warning("ALERT [%s] %s", alert_type, message)


def collect_alerts(cpu_percent, mem_percent, disks):
    """Build the alert list and write new ones to dashboard.log."""
    alerts = []

    if cpu_percent >= LIMITS["cpu"]:
        msg = "CPU usage is %.1f%% (limit %d%%)" % (cpu_percent, LIMITS["cpu"])
        alerts.append({"type": "cpu", "message": msg})
        write_alert_once("cpu", msg)

    if mem_percent >= LIMITS["memory"]:
        msg = "Memory usage is %.1f%% (limit %d%%)" % (mem_percent, LIMITS["memory"])
        alerts.append({"type": "memory", "message": msg})
        write_alert_once("memory", msg)

    for disk in disks:
        if disk["percent"] >= LIMITS["disk"]:
            msg = "Disk %s is %.1f%% full (limit %d%%)" % (
                disk["mount"], disk["percent"], LIMITS["disk"])
            alerts.append({"type": "disk", "message": msg})
            write_alert_once("disk:" + disk["mount"], msg)

    return alerts


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    """Serve the single page dashboard."""
    return render_template("index.html")


@app.route("/api/stats")
def api_stats():
    """Return every metric the dashboard needs as one JSON object."""
    sort_key = request.args.get("sort", "cpu")
    if sort_key not in ("cpu", "mem"):
        sort_key = "cpu"

    cpu = collect_cpu()
    memory = collect_memory()
    disks = collect_disks()
    network = collect_network()
    disk_io = collect_disk_io()
    activity = collect_system_activity()
    users = collect_users()
    # HEAVY_SEMAPHORE (from algorithms.py) limits how many process scans run
    # at the same time, so a burst of requests cannot overload the machine.
    with algorithms.heavy_semaphore().acquire():
        processes, process_total, state_counts, total_threads = collect_processes(sort_key)
    alerts = collect_alerts(cpu["percent"], memory["percent"], disks)

    boot_time = psutil.boot_time()
    uptime = int(time.time() - boot_time)

    return jsonify({
        "hostname": socket.gethostname(),
        "os_version": read_os_release(),
        "kernel": platform.release(),
        "uptime": uptime,
        "boot_time": int(boot_time),
        "environment": {
            "type": _environment,
            "is_virtual": _environment != "physical",
        },
        "cpu": cpu,
        "memory": memory,
        "disks": disks,
        "disk_io": disk_io,
        "network": network,
        "activity": activity,
        "users": users,
        "processes": processes,
        "process_total": process_total,
        "process_states": state_counts,
        "process_threads": total_threads,
        "alerts": alerts,
        "limits": LIMITS,
    })


@app.route("/api/kill", methods=["POST"])
def api_kill():
    """Stop a process by PID using SIGTERM."""
    data = request.get_json(silent=True) or {}
    pid = data.get("pid")

    # Validate the PID value itself.
    if not isinstance(pid, int):
        return jsonify({"ok": False, "error": "pid must be an integer"}), 400

    # Never allow killing PID 1 (init/systemd) or the dashboard itself.
    own_pid = os.getpid()
    if pid <= 1:
        return jsonify({"ok": False, "error": "Refusing to stop PID %d (init/systemd)" % pid}), 400
    if pid == own_pid:
        return jsonify({"ok": False, "error": "Refusing to stop the dashboard itself"}), 400

    try:
        proc = psutil.Process(pid)
        name = proc.name()
        proc.terminate()  # sends SIGTERM
    except psutil.NoSuchProcess:
        return jsonify({"ok": False, "error": "No such process: %d" % pid}), 404
    except psutil.AccessDenied:
        return jsonify({"ok": False,
                        "error": "Permission denied: run the dashboard with sudo to stop PID %d" % pid}), 403
    except Exception as exc:
        return jsonify({"ok": False, "error": "Failed to stop PID %d: %s" % (pid, exc)}), 500

    # LOG_LOCK serialises the write to dashboard.log.
    with algorithms.log_lock():
        log.info("STOP pid=%d name=%s", pid, name)
    return jsonify({"ok": True, "message": "SIGTERM sent to %s (PID %d)" % (name, pid)})


# ---------------------------------------------------------------------------
# OS algorithm routes (the "OS Algorithms" tab)
# ---------------------------------------------------------------------------

@app.route("/api/schedule")
def api_schedule():
    """CPU scheduling: FCFS / SJF / Priority / Round Robin.

    Query: ?algo=fcfs|sjf|priority|rr  &quantum=<seconds>
    Input: the top 10 live processes (burst = CPU time, priority = nice).
    """
    algo = (request.args.get("algo") or "fcfs").lower()
    if algo not in ("fcfs", "sjf", "priority", "rr"):
        algo = "fcfs"

    try:
        quantum = float(request.args.get("quantum", 2))
    except (TypeError, ValueError):
        quantum = 2.0
    if quantum <= 0:
        quantum = 2.0

    processes = collect_schedulable_processes(TOP_PROCESSES)
    if not processes:
        return jsonify({"error": "no processes available"}), 503

    result = algorithms.schedule(processes, algo, quantum)
    comparison = algorithms.compare_scheduling(processes, quantum)

    return jsonify({
        "processes": processes,
        "selected": algo,
        "quantum": quantum,
        "result": result,
        "comparison": comparison,
        "unit": "s",
        "note": ("Arrival time assumed 0 (live snapshot). burst = CPU time "
                 "used so far, priority = nice (lower runs first)."),
    })


@app.route("/api/allocate")
def api_allocate():
    """Contiguous memory allocation: First Fit / Best Fit / Worst Fit.

    Query: ?algo=first|best|worst  &blocks=<comma separated MB sizes>
    Input: block sizes from the user; process sizes are the live RSS values.
    """
    algo = (request.args.get("algo") or "first").lower()
    if algo not in ("first", "best", "worst"):
        algo = "first"

    blocks = parse_int_list(request.args.get("blocks"))
    if not blocks:
        blocks = [64, 128, 256, 512, 1024]   # MB, used when none are supplied

    processes = collect_memory_processes(6)
    if not processes:
        return jsonify({"error": "no processes available"}), 503

    result = algorithms.allocate(blocks, processes, algo)
    comparison = algorithms.compare_allocation(blocks, processes)

    return jsonify({
        "blocks": blocks,
        "processes": processes,
        "selected": algo,
        "result": result,
        "comparison": comparison,
        "unit": "MB",
        "note": ("Each block holds one process; unused space inside a used "
                 "block is internal fragmentation."),
    })


@app.route("/api/pagereplace")
def api_pagereplace():
    """Page replacement: FIFO / LRU.

    Query: ?algo=fifo|lru  &ref=7,0,1,2,...  &frames=3
    Also returns the real page-fault counters from /proc/vmstat.
    """
    algo = (request.args.get("algo") or "fifo").lower()
    if algo not in ("fifo", "lru"):
        algo = "fifo"

    reference = parse_int_list(request.args.get("ref"))
    if not reference:
        reference = DEFAULT_REFERENCE

    try:
        frames = int(request.args.get("frames", 3))
    except (TypeError, ValueError):
        frames = 3
    frames = max(1, min(frames, 16))

    result = algorithms.page_replace(algo, reference, frames)
    comparison = algorithms.compare_page_replacement(reference, frames)

    return jsonify({
        "selected": algo,
        "result": result,
        "comparison": comparison,
        "real_faults": read_vmstat_pagefaults(),
        "note": ("Page faults counted for the reference string. "
                 "real_faults are the machine-wide counters from /proc/vmstat."),
    })


@app.route("/api/sync")
def api_sync():
    """Status of the synchronization primitives (locks + semaphore)."""
    return jsonify(algorithms.sync_status())


# ---------------------------------------------------------------------------
# Startup
# ---------------------------------------------------------------------------

def print_startup_info(host, port, vm_mode):
    """Print which mode is active and the URLs to open."""
    mode_name = "VM mode" if vm_mode else "LOCAL mode"
    print("=" * 62)
    print(" Linux System Monitoring Dashboard (CSE 402)")
    print("=" * 62)
    print(" Mode          : %s" % mode_name)
    print(" Bind address  : %s:%d" % (host, port))
    print(" Environment   : %s" % _environment)
    print(" Log file      : %s" % LOG_FILE)

    if vm_mode:
        print("-" * 62)
        print(" Guest IPv4 addresses (use the Host-only adapter IP):")
        for iface, addr in get_ipv4_addresses():
            print("   %-12s %s" % (iface, addr))
        print("-" * 62)
        print(" From Windows open:  http://127.0.0.1:%d" % port)
        print("   (works when VirtualBox NAT port forwarding host 127.0.0.1:%d -> guest %d is set)"
              % (port, port))
        print(" WARNING: 0.0.0.0 exposes the stop-process button to anyone on the network.")
    else:
        print("-" * 62)
        print(" Open in a browser on this Ubuntu machine:")
        print("   http://127.0.0.1:%d" % port)
    print("=" * 62)


def parse_args():
    """Parse command line arguments and environment variables."""
    parser = argparse.ArgumentParser(
        description="Linux system monitoring dashboard (CSE 402).")
    parser.add_argument("--vm", action="store_true",
                        help="VM mode: bind 0.0.0.0 so the Windows host can reach it")
    parser.add_argument("--host", default=None,
                        help="bind address (overrides --vm / DASHBOARD_HOST)")
    parser.add_argument("--port", type=int, default=None,
                        help="port to listen on (overrides DASHBOARD_PORT)")
    args = parser.parse_args()

    # Priority: explicit --host/--port  >  environment variable  >  mode default.
    host = args.host or os.environ.get("DASHBOARD_HOST")
    if not host:
        host = "0.0.0.0" if args.vm else "127.0.0.1"

    port = args.port
    if port is None:
        port = int(os.environ.get("DASHBOARD_PORT", "5000"))

    return host, port, args.vm


def main():
    global _environment

    host, port, vm_mode = parse_args()

    # Detect the environment once, before serving any request.
    _environment = detect_environment()

    # Prime psutil so the first /api/stats call has a meaningful CPU value.
    psutil.cpu_percent(interval=None)
    psutil.cpu_percent(interval=None, percpu=True)
    psutil.cpu_times_percent(interval=None)

    print_startup_info(host, port, vm_mode)

    # Flask built-in server: debug off, threaded so polling stays responsive.
    app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
