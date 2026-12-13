# Strata Request Monitor

A lightweight, zero-dependency Tkinter GUI that starts alongside [Strata](https://github.com/Niko1221/Strata) and shows **which clients are sending inference requests** to your local Strata server in real time.

## Features

- **Grouped Client View:** Automatically groups incoming requests by client (`Hermes Agent`, `Strata Web UI`, `PowerShell`, `curl`, `Python Client`, or `LAN Device (<ip>)`), showing request count, IP address, local Windows process + PID, and last endpoint.
- **Click-to-Filter Live Feed:** Click any client to filter the live request stream to that client, or click **All Clients** to see everything.
- **LAN vs. Local Highlighting:** Local requests are highlighted in green/purple (Hermes), while non-loopback LAN requests are flagged in amber so unexpected network traffic stands out immediately.
- **Full Request Inspector:** Click any request row to inspect its timestamp, client IP:port, Windows PID, executable name, full command line, and HTTP headers (`User-Agent`, `Origin`, `Referer`, `X-Forwarded-For`, `X-Title`).
- **Single-Instance Auto-Start:** Uses a Windows mutex so restarting Strata never opens duplicate monitor windows.

## Requirements

- Windows 10/11
- Python 3.10+ with standard library `tkinter` (no third-party packages required)
- Strata server configured to append JSONL request entries to `~/.strata/requests.jsonl`

## Usage

Run manually:

```bat
launch_monitor.bat
```

Or with Python directly:

```sh
python monitor.py --port 8080 --log %USERPROFILE%\.strata\requests.jsonl
```

### Environment Variables

- `STRATA_REQUEST_LOG` — Override path to `requests.jsonl` (default: `~/.strata/requests.jsonl`)
- `STRATA_MONITOR_PORT` — Strata server port for the online status badge (default: `8080`)
- `STRATA_NO_MONITOR=1` — Set before starting Strata if you want to skip auto-launching the GUI

## JSONL Event Format

Each line appended to `~/.strata/requests.jsonl` is a JSON object:

```json
{
  "ts": "01:27:45",
  "method": "POST",
  "path": "/v1/chat/completions",
  "ip": "127.0.0.1",
  "port": 62213,
  "pid": 22904,
  "process": "python.exe",
  "cmdline": "... hermes_cli.main ...",
  "user_agent": "OpenAI/Python 1.x"
}
```

## License

MIT
