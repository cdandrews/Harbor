# Harbor

A small, self-contained network monitor for a headless Intel Mac. Its browser dashboard shows internet outages, start/end times, duration, DNS failures, router nonresponses, partial connectivity, and gaps when monitoring was unavailable. All data stays on the Mac. The dashboard needs no internet access or third-party assets.

## Requirements

- macOS, including Sequoia; Python 3.9 or newer with SQLite support.
- No pip packages, Homebrew, Docker, Node, or compilation.
- If Python is missing, use a stable **macOS universal2 installer** from [python.org](https://www.python.org/downloads/macos/). The Python project documents [Intel and Apple Silicon support](https://docs.python.org/3/using/mac.html). An OCLP installation still needs testing on the actual hardware.

## Quick start

On the Mac mini, open Terminal in this folder:

```sh
python3 harbor.py
```

Visit `http://localhost:8787` on the mini, or `http://MAC-MINI-IP:8787` from another device on the same network. Replace `MAC-MINI-IP` with its LAN address. The terminal must stay open for this quick-start mode. Stop with Control-C.

The dashboard is read-only and intended for a trusted home network. Anyone who can reach port 8787 can read its history. Do not port-forward it to the internet. For access only on the mini, add `--bind 127.0.0.1`.

## Run continuously, even before login

From this folder, using a working Python installation:

```sh
sudo /absolute/path/to/python3 install.py
```

For an official Python installation this is normally `/usr/local/bin/python3`; check `command -v python3` first. The installer uses that exact interpreter. It installs a launch daemon that starts at boot and restarts if it exits. It runs as your regular Mac account, not root. macOS may request permission for incoming connections; allow it on your trusted home network if you want to open the dashboard from other devices.

Installed files:

- `/Library/Application Support/Harbor/app` — application
- `/Library/Application Support/Harbor/config.json` — settings
- `/Library/Application Support/Harbor/data/harbor.sqlite3` — history
- `/Library/Application Support/Harbor/data/harbor.log` — rotating diagnostic logs
- `/Library/Application Support/Harbor/data/startup.log` — startup failures
- `/Library/LaunchDaemons/local.harbor.monitor.plist` — boot service

Quick-start mode stores history under `~/Library/Application Support/Harbor` instead. If you have useful quick-start history, stop the quick-start process and migrate it before switching modes; use SQLite's backup API or copy the database only after all writers have stopped.

Status:

```sh
sudo launchctl print system/local.harbor.monitor
```

Restart after changing settings:

```sh
sudo launchctl kickstart -k system/local.harbor.monitor
```

Disable while preserving all history:

```sh
sudo /absolute/path/to/python3 install.py --stop
```

Run the installer again to re-enable. It preserves existing settings and the database.

For a headless monitor, configure the Mac not to sleep automatically while plugged in. Harbor does not silently change power settings. It cannot monitor while asleep or shut down. FileVault may require disk unlock after a reboot before any service can run. Ethernet provides a steadier vantage point than Wi-Fi if available.

## What is measured

Internet interval: 1 second. Internet probes run concurrently with a three-second timeout:

- **LAN:** ping the default IPv4 gateway only after all WAN destinations fail.
- **WAN:** TCP connections to Cloudflare `1.1.1.1:443`, Google `8.8.8.8:443`, and Quad9 `9.9.9.9:443`.
- **DNS:** system lookups of `example.com` and `www.apple.com`, each in a timeout-bounded subprocess, every 15 seconds in the background. DNS never delays WAN observations.

All WAN destinations failing produces an internet outage. Some failing produces partial connectivity. DNS is shown only in Right now. DNS and standalone router events, including historical ones, are excluded from the history chart, issue log, and export. Original stored observations are preserved. During an outage, router results provide a clue about cause, not a definitive diagnosis.

The three IPs are configurable destinations, not a promise that those services will always accept connections. If one target is persistently unavailable while browsing works, choose another independent, known reachable IP/port in the configuration. A VPN or firewall can affect what the mini sees.

This tests reachability, not bandwidth, HTTPS content, all applications, every LAN device, or IPv6. DNS caching can mask resolver outages. No packets or browsing contents are captured. Each internet round makes three TCP connections; router pings occur during outages and DNS runs separately every 15 seconds; no speed tests or continuous downloads run.

## History and accuracy

Outages start at the first failed observation and end at the first successful observation. Boundaries are approximate to the check interval plus probe duration. Very short interruptions between checks may be missed. Multiple failed WAN destinations are required, but a single failed round is logged so brief issues are not discarded.

Each observation covers at most the next expected interval unless subsequent checks extend it. Long interruptions, service restarts, sleep, and power loss break continuity. Their unobserved time is excluded from both uptime and downtime. An outage interrupted by missing observations ends with **Observation stopped**, not an invented recovery time. A new outage is created if connectivity is still absent when monitoring resumes.

Dashboard availability is WAN reachability during observed time; partial connectivity is logged separately; DNS and router results do not change WAN availability. Before installation there is no historical data to recover. Raw readings and latency charts are retained for 14 days; compact issue and availability periods are kept indefinitely. SQLite reuses freed pages after pruning. Typical disk usage depends on checks and failures; the retention setting caps raw history by age, not bytes.

Hover over either chart for a vertical guide and date/time details. Response-time tooltips label the aggregation window and average; gaps have no invented value. Use the date selector to review a past window, filter the issue log, or export CSV. Table durations show the full incident; summary downtime counts only the portion within the selected range. CSV includes both durations, evidence, and UTC timestamps. The screen uses your browser's local time zone. Date windows can span up to one year.

## Configuration

Copy `config.example.json` to a working location and use `--config PATH`, or edit the installed `config.json` and restart the service. Supported settings include interval (1–300 seconds), timeout (1–5 seconds), gateway (`auto` or an IPv4 address), raw history retention, listening address/port, WAN destinations, and DNS names.

## Preview and checks

```sh
python3 harbor.py --demo --data /tmp/harbor-demo --bind 127.0.0.1 --port 8788
python3 -m unittest discover -s tests -v
```

Demo mode is clearly labeled, generates simulated history in a separate database, and makes no network probes. It is a static snapshot, so its latest observation eventually becomes stale. Never treat its figures as real measurements.

## Backup

The database is the important file. Use SQLite's online backup facility while monitoring is active, or stop Harbor before copying its data folder (including any WAL files). Keep backups on another machine if you want history to survive a disk failure.

Implementation reference: Apple's [launchd documentation](https://developer.apple.com/library/archive/documentation/MacOSX/Conceptual/BPSystemStartup/Chapters/CreatingLaunchdJobs.html) and [ping manual source](https://github.com/apple-oss-distributions/network_cmds/blob/main/ping.tproj/ping.8).
