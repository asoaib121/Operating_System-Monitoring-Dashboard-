# Linux System Monitoring Dashboard — CSE 402 (Operating System Lab)

A small web dashboard that shows live metrics of the Ubuntu machine it runs on
(CPU, memory, disks, network, processes) and lets you stop a process with
SIGTERM.

- **Backend:** Python 3 + Flask + psutil
- **Frontend:** one `templates/index.html` with inline CSS and vanilla JavaScript
  (no frameworks, no build step)
- **Offline friendly:** no CDN, no external fonts, no external JS/CSS. The chart
  is drawn with the plain HTML `<canvas>` API.

Every metric comes from a Linux kernel interface — `/proc/stat`,
`/proc/meminfo`, `/proc/net/dev`, `/proc/diskstats`, `/proc/loadavg`,
`/proc/<pid>/`, `/etc/os-release`, utmp and `statvfs`. The comments in `app.py`
say which source each function reads.

## Features

- **CPU** — total and per-core usage, frequency, load average, and a full
  `/proc/stat` time breakdown (user / nice / system / irq / softirq / steal /
  iowait / idle).
- **Memory** — RAM used / available / total and swap.
- **Disks** — usage for every real partition (snap/loop mounts filtered out).
- **Disk I/O** — read/write speed per second from `/proc/diskstats`.
- **Network** — download/upload speed and established TCP connections.
- **Scheduler activity** — context switches and interrupts (total and per
  second), useful for the OS lab viva.
- **Processes** — top 10 by CPU or memory with PID, name, user, state, CPU %,
  memory %, thread count and nice value; per-state counts; and a **Stop**
  button (SIGTERM).
- **Alerts** — banner + `dashboard.log` when CPU ≥ 90 %, memory ≥ 85 % or a
  disk ≥ 80 % (thresholds in the `LIMITS` dictionary at the top of `app.py`).
- **Environment** — detects whether it runs on physical hardware or in a VM
  (`systemd-detect-virt`).
- **OS Algorithms tab** — CPU scheduling (FCFS / SJF / Priority / Round Robin),
  memory allocation (First / Best / Worst Fit), page replacement (FIFO / LRU)
  and a live view of the synchronization primitives (Lock + Semaphore). See
  section 8.


```
linux-dashboard/
  app.py             # Flask backend + API routes
  algorithms.py      # OS algorithms (scheduling, memory, paging, sync)
  templates/index.html
  requirements.txt   # flask, psutil
  run.sh             # helper launcher
  README.md
  dashboard.log      # created at runtime
```

---

## 1. Install

Ubuntu 24.04 blocks a global `pip install` (`externally-managed-environment`).
Pick **one** of the two options below.

### Option A — system packages (quickest)

```bash
sudo apt update
sudo apt install python3-flask python3-psutil
```

Then run with `python3 app.py`.

### Option B — virtual environment (recommended)

```bash
cd linux-dashboard
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

Then run with `python3 app.py` (inside the activated venv). `run.sh` will also
detect and use `venv/` automatically.

---

## 2. Run

| Mode | Command | Binds |
| --- | --- | --- |
| LOCAL (default) | `python3 app.py` | `127.0.0.1:5000` |
| VM | `python3 app.py --vm` | `0.0.0.0:5000` |

Helper script (does the same, and uses `venv/` if present):

```bash
chmod +x run.sh     # once
./run.sh            # local
./run.sh --vm       # VM mode
```

Custom host / port:

```bash
python3 app.py --host 0.0.0.0 --port 8080
DASHBOARD_HOST=0.0.0.0 DASHBOARD_PORT=8080 python3 app.py
```

Priority: `--host` / `--port` → `DASHBOARD_HOST` / `DASHBOARD_PORT` → mode default.

Then open the URL printed at startup:

- LOCAL mode → <http://127.0.0.1:5000>
- VM mode → <http://127.0.0.1:5000> from the Windows host (with NAT port
  forwarding), or `http://<guest-ip>:5000` with a Host-only adapter.

---

## 3. VM mode (Ubuntu in VirtualBox, browser on Windows 11)

### Option 1 — NAT + port forwarding (default)

1. VirtualBox → select the VM → **Settings → Network → Adapter 1**.
2. Attached to: **NAT**.
3. Expand **Advanced → Port Forwarding → +** and add a rule:

   | Name | Protocol | Host IP | Host Port | Guest IP | Guest Port |
   | --- | --- | --- | --- | --- | --- |
   | dashboard | TCP | 127.0.0.1 | 5000 | (blank) | 5000 |

4. Start the guest in VM mode: `python3 app.py --vm`.
5. On Windows open <http://127.0.0.1:5000>.

### Option 2 — Host-only adapter

1. **Settings → Network → Adapter 2 → Host-only Adapter** (enable it).
2. Find the guest IP: `ip a` (look for `192.168.56.x`).
3. Start the guest: `python3 app.py --vm`.
4. On Windows open `http://192.168.56.x:5000`.

---

## 4. Security warning

`--vm` binds to **0.0.0.0**, which exposes the dashboard — **including the
Stop-process button** — to every machine that can reach the guest.

- Prefer **NAT with Host IP `127.0.0.1`** (only your Windows host can reach it)
  or a **Host-only adapter** (only the host/VM range can reach it).
- **Do not use Bridged mode on university or public Wi-Fi.** Anyone on that
  network could stop your processes.
- To stop a process that belongs to another user you must run the dashboard with
  `sudo`. Only do that when you trust who can reach the port.

---

## 5. Troubleshooting

| Symptom | Likely cause | Fix |
| --- | --- | --- |
| `Address already in use` / port busy | Something already listens on 5000 | `ss -tlnp \| grep 5000`, then stop that program or run with `--port 8080` |
| `ModuleNotFoundError: No module named 'flask'` / `'psutil'` | Dependencies not installed | `sudo apt install python3-flask python3-psutil` **or** activate the venv: `source venv/bin/activate` |
| Page does not open from Windows | Binding / firewall | Check `ss -tlnp \| grep 5000` shows `0.0.0.0:5000` (not `127.0.0.1`), then check the Ubuntu firewall with `sudo ufw status` (allow 5000 if needed) and confirm the port-forwarding rule |
| "Permission denied" when stopping a process | The process belongs to another user (needs root) | Run with `sudo python3 app.py` |
| `externally-managed-environment` on `pip install` | Ubuntu 24.04 protects system Python | Use Option A (apt) or Option B (venv) in section 1 |
| Chart area is empty | Fewer than 2 samples collected yet | It fills in within a few seconds |

---

## 6. How to test

Create CPU load and watch the dashboard:

```bash
# In one terminal, generate load on one CPU core:
yes > /dev/null

# Generate load on all cores:
for i in $(seq $(nproc)); do yes > /dev/null & done
```

Open the dashboard and check that:

- the CPU tile and chart rise to ~100 % (on one core),
- `yes` appears near the top of the Process table when sorted by CPU,
- the red alert banner appears when CPU ≥ 90 %.

Stop the load:

```bash
pkill yes
```

You can also click **Stop** on the `yes` process in the table (it sends
SIGTERM) — the action is written to `dashboard.log`.

---

## 7. API reference

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/` | The dashboard page |
| `GET` | `/api/stats?sort=cpu\|mem` | All metrics as JSON (add `sort=mem` to sort processes by memory) |
| `POST` | `/api/kill` | Body `{"pid": 1234}` → sends SIGTERM. Rejects PID ≤ 1 and the dashboard's own PID |
| `GET` | `/api/schedule?algo=fcfs\|sjf\|priority\|rr&quantum=N` | CPU scheduling on the top 10 processes (`burst` = CPU time, `priority` = nice). Returns the Gantt chart, per-process waiting/turnaround times and averages, plus a comparison of all four algorithms |
| `GET` | `/api/allocate?algo=first\|best\|worst&blocks=64,128,256,512,1024` | Contiguous memory allocation. Process sizes come from real RSS (MB); `blocks` is an optional comma-separated list. Returns block assignment, internal fragmentation and unallocated processes |
| `GET` | `/api/pagereplace?algo=fifo\|lru&ref=7,0,1,...&frames=3` | Page replacement. Returns the step-by-step frame table, total page faults, a FIFO-vs-LRU comparison and the real page-fault counters from `/proc/vmstat` |
| `GET` | `/api/sync` | Live status of the `LOG_LOCK`, `METRICS_LOCK` and the heavy-request `HEAVY_SEMAPHORE` (acquisitions, waiters, remaining permits) |

The `/api/stats` JSON contains: `hostname`, `os_version`, `kernel`, `uptime`,
`boot_time`, `environment`, `cpu` (usage, per-core, times, freq, load), `memory`,
`disks`, `disk_io`, `network`, `activity` (context switches / interrupts),
`users`, `processes`, `process_total`, `process_states`, `process_threads`,
`alerts` and `limits`.


Quick check from the terminal:

```bash
curl -s http://127.0.0.1:5000/api/stats | python3 -m json.tool
curl -s -X POST http://127.0.0.1:5000/api/kill \
     -H 'Content-Type: application/json' -d '{"pid": 1}'   # must be rejected
```

---

## 8. OS Algorithms tab

Open the **OS Algorithms** tab in the page (top-right of the header). All
algorithm code lives in [`algorithms.py`](algorithms.py) as pure functions, and
each one is exposed through a small Flask route in `app.py`. Wherever possible
the inputs are taken from **live psutil data** instead of being hard-coded, so
every algorithm runs on the real state of the machine.

### 8.1 CPU Scheduling

- **Algorithms:** FCFS, SJF (shortest burst first), Priority (lower Linux nice
  value = higher priority, matching the kernel), Round Robin with a
  **configurable quantum**.
- **Input:** the top 10 processes by CPU time. `burst` = process CPU time
  (user + system), `priority` = the process nice value. All are assumed to
  arrive at time 0.
- **Output:** a `<canvas>` Gantt chart, a table with per-process waiting and
  turnaround times, and the average waiting/turnaround for the chosen algorithm
  plus a comparison row for all four.
- **Route:** `/api/schedule?algo=fcfs|sjf|priority|rr&quantum=2`

### 8.2 Memory Allocation (contiguous)

- **Algorithms:** First Fit, Best Fit, Worst Fit.
- **Input:** memory block sizes (default `64,128,256,512,1024` MB, editable in
  the UI) and process sizes taken from the real RSS of running processes.
- **Output:** which process was placed in which block, the leftover space in
  each block (internal fragmentation), and the list of processes that could not
  be allocated.
- **Route:** `/api/allocate?algo=first|best|worst&blocks=64,128,256,...`

### 8.3 Page Replacement

- **Algorithms:** FIFO and LRU.
- **Input:** a reference string (default is the classic Silberschatz string
  `7,0,1,2,0,3,0,4,2,3,0,3,2,1,2,0,1,7,0,1`) and the number of frames.
- **Output:** a step-by-step frame table, total page faults, and a FIFO-vs-LRU
  comparison. The real page-fault counters (`pgfault` / `pgmajfault`) are also
  read from `/proc/vmstat` and shown for reference.
- **Route:** `/api/pagereplace?algo=fifo|lru&ref=...&frames=3`

### 8.4 Synchronization

The backend uses two standard primitives (also declared in `algorithms.py`) so
shared state cannot be corrupted by the threaded Flask server:

- **`threading.Lock`** — `LOG_LOCK` protects writes to `dashboard.log`
  (alerts and kill actions); `METRICS_LOCK` protects the shared caches and the
  previous-counter state used to compute rates (network, disk I/O, activity).
- **`threading.Semaphore`** — `HEAVY_SEMAPHORE` (3 permits) limits how many
  expensive requests (the process scan in `/api/stats`) run at the same time.

The tab shows the live status of each primitive — number of acquisitions,
current waiters and remaining permits — refreshed every few seconds from
`/api/sync`.

