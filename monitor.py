"""Strata Request Monitor — lightweight live GUI showing which clients send requests to Strata."""
from __future__ import annotations

import ctypes
import json
import os
import sys
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
import tkinter as tk
from tkinter import ttk


DEFAULT_LOG_PATH = Path.home() / ".strata" / "requests.jsonl"
DEFAULT_PORT = 8080
POLL_MS = 400
HEALTH_MS = 3000

# Modern dark palette
BG = "#0f1117"
SURFACE = "#171a23"
SURFACE_ALT = "#1e2230"
BORDER = "#2a3042"
FG = "#e6e9f2"
FG_DIM = "#8b93a7"
ACCENT = "#60a5fa"
GREEN = "#34d399"
AMBER = "#fbbf24"
RED = "#f87171"
PURPLE = "#c084fc"


def acquire_single_instance_mutex(name: str = "Global\\StrataRequestMonitorMutex") -> object | None:
    """Prevent duplicate monitor windows when Strata restarts."""
    if sys.platform != "win32":
        return True
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, name)
    ERROR_ALREADY_EXISTS = 183
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        if handle:
            kernel32.CloseHandle(handle)
        return None
    return handle


def classify_client(ev: dict) -> tuple[str, str]:
    """Return (client_label, source_kind) where source_kind is 'local' or 'lan'."""
    ip = str(ev.get("ip") or "")
    is_local = ip in ("127.0.0.1", "::1", "localhost")
    source = "local" if is_local else "lan"

    if ev.get("client_label"):
        return str(ev["client_label"]), source

    ua = str(ev.get("user_agent") or "")
    ua_l = ua.lower()
    ref = str(ev.get("referer") or "").lower()
    orig = str(ev.get("origin") or "").lower()
    proc = str(ev.get("process") or "")
    proc_l = proc.lower()
    cmd = str(ev.get("cmdline") or "").lower()
    x_title = str(ev.get("x_title") or "").strip()

    if x_title:
        return (x_title if is_local else f"{x_title} ({ip})"), source
    if "hermes" in cmd or "hermes" in ua_l:
        return "Hermes Agent", source
    if is_local and any(h in (ref + " " + orig) for h in ("127.0.0.1:", "localhost:")) and any(
        b in ua_l for b in ("mozilla/", "chrome/", "firefox/", "edg/")
    ):
        return "Strata Web UI", source
    if not is_local:
        if "mozilla/" in ua_l:
            return f"LAN Browser ({ip})", source
        if "openai" in ua_l or "python" in ua_l:
            return f"LAN Python/API ({ip})", source
        return f"LAN Device ({ip})", source
    if "powershell" in proc_l or "pwsh" in proc_l:
        return "PowerShell", source
    if "curl" in proc_l or "curl/" in ua_l:
        return "curl", source
    if "node" in proc_l:
        return "Node.js App", source
    if "python" in proc_l:
        return "Python Client", source
    if proc:
        return proc, source
    if ua:
        return ua.split()[0][:32], source
    return f"Local ({ip})", source


@dataclass
class ClientStats:
    key: str
    label: str
    source: str
    ip: str
    process: str = ""
    pid: int | None = None
    count: int = 0
    last_ts: str = ""
    last_path: str = ""
    user_agent: str = ""
    cmdline: str = ""
    events: list[dict] = field(default_factory=list)


class StrataMonitorApp:
    def __init__(self, root: tk.Tk, log_path: Path, port: int) -> None:
        self.root = root
        self.log_path = log_path
        self.port = port
        self.paused = False
        self.selected_client_key: str | None = None
        self.file_pos = 0
        self.all_events: list[dict] = []
        self.clients: dict[str, ClientStats] = {}
        self._row_to_event: dict[str, dict] = {}
        self._last_health_check = 0.0

        self.root.title("Strata Request Monitor")
        self.root.geometry("1040x680")
        self.root.minsize(780, 500)
        self.root.configure(bg=BG)

        self._setup_styles()
        self._build_ui()
        self._load_existing()
        self._schedule_poll()

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=FG, fieldbackground=SURFACE)
        style.configure("TFrame", background=BG)
        style.configure("Card.TFrame", background=SURFACE)
        style.configure("TLabel", background=BG, foreground=FG, font=("Segoe UI", 10))
        style.configure("Dim.TLabel", background=BG, foreground=FG_DIM, font=("Segoe UI", 9))
        style.configure("Header.TLabel", background=BG, foreground=FG, font=("Segoe UI Semibold", 13))
        style.configure("Section.TLabel", background=BG, foreground=FG, font=("Segoe UI Semibold", 10))
        style.configure(
            "Action.TButton",
            background=SURFACE_ALT,
            foreground=FG,
            bordercolor=BORDER,
            lightcolor=SURFACE_ALT,
            darkcolor=SURFACE_ALT,
            padding=(10, 4),
            font=("Segoe UI", 9),
        )
        style.map("Action.TButton", background=[("active", "#2a3147")])
        style.configure(
            "Treeview",
            background=SURFACE,
            foreground=FG,
            fieldbackground=SURFACE,
            bordercolor=BORDER,
            rowheight=25,
            font=("Consolas", 9),
        )
        style.configure(
            "Treeview.Heading",
            background=SURFACE_ALT,
            foreground=FG_DIM,
            bordercolor=BORDER,
            font=("Segoe UI Semibold", 9),
            relief="flat",
        )
        style.map("Treeview", background=[("selected", "#26334d")], foreground=[("selected", FG)])
        style.map("Treeview.Heading", background=[("active", "#262c3d")])

    def _build_ui(self) -> None:
        # Top bar
        top = ttk.Frame(self.root)
        top.pack(fill="x", padx=14, pady=(12, 8))

        left_top = ttk.Frame(top)
        left_top.pack(side="left", fill="x", expand=True)
        ttk.Label(left_top, text="Strata Request Monitor", style="Header.TLabel").pack(side="left")

        self.status_badge = tk.Label(
            left_top,
            text="  CHECKING...  ",
            bg=SURFACE_ALT,
            fg=FG_DIM,
            font=("Segoe UI Semibold", 8),
            padx=6,
            pady=2,
        )
        self.status_badge.pack(side="left", padx=(12, 0))

        self.stats_label = ttk.Label(left_top, text="0 requests · 0 clients · 0 LAN", style="Dim.TLabel")
        self.stats_label.pack(side="left", padx=(14, 0))

        btns = ttk.Frame(top)
        btns.pack(side="right")

        self.topmost_var = tk.BooleanVar(value=False)
        self.topmost_btn = ttk.Checkbutton(
            btns, text="Always on top", variable=self.topmost_var, command=self._toggle_topmost
        )
        self.topmost_btn.pack(side="left", padx=(0, 10))

        self.pause_btn = ttk.Button(btns, text="Pause", style="Action.TButton", command=self._toggle_pause)
        self.pause_btn.pack(side="left", padx=(0, 6))

        ttk.Button(btns, text="All Clients", style="Action.TButton", command=self._show_all_clients).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(btns, text="Clear", style="Action.TButton", command=self._clear_view).pack(side="left")

        # Main vertical paned layout
        paned = ttk.PanedWindow(self.root, orient="vertical")
        paned.pack(fill="both", expand=True, padx=14, pady=(0, 10))

        # --- Upper pane: Clients summary ---
        clients_frame = ttk.Frame(paned)
        hdr1 = ttk.Frame(clients_frame)
        hdr1.pack(fill="x", pady=(0, 4))
        ttk.Label(hdr1, text="Clients Sending Requests", style="Section.TLabel").pack(side="left")
        ttk.Label(hdr1, text="Click a client to filter the feed below", style="Dim.TLabel").pack(side="right")

        c_cols = ("client", "source", "ip", "process", "count", "last_seen", "last_endpoint")
        self.clients_tree = ttk.Treeview(clients_frame, columns=c_cols, show="headings", height=7)
        c_cfg = [
            ("client", "Client", 210, "w"),
            ("source", "Source", 70, "center"),
            ("ip", "IP Address", 120, "w"),
            ("process", "Process / PID", 190, "w"),
            ("count", "Reqs", 60, "e"),
            ("last_seen", "Last Seen", 85, "center"),
            ("last_endpoint", "Last Endpoint", 180, "w"),
        ]
        for col, text, w, anchor in c_cfg:
            self.clients_tree.heading(col, text=text)
            self.clients_tree.column(col, width=w, anchor=anchor, minwidth=50)

        self.clients_tree.tag_configure("lan", foreground=AMBER)
        self.clients_tree.tag_configure("hermes", foreground=PURPLE)
        self.clients_tree.tag_configure("local", foreground=GREEN)

        c_scroll = ttk.Scrollbar(clients_frame, orient="vertical", command=self.clients_tree.yview)
        self.clients_tree.configure(yscrollcommand=c_scroll.set)
        self.clients_tree.pack(side="left", fill="both", expand=True)
        c_scroll.pack(side="right", fill="y")
        self.clients_tree.bind("<<TreeviewSelect>>", self._on_select_client)
        paned.add(clients_frame, weight=2)

        # --- Lower pane: Live request feed + details ---
        feed_outer = ttk.Frame(paned)
        hdr2 = ttk.Frame(feed_outer)
        hdr2.pack(fill="x", pady=(6, 4))
        self.feed_title = ttk.Label(hdr2, text="Live Request Feed (All Clients)", style="Section.TLabel")
        self.feed_title.pack(side="left")
        ttk.Label(hdr2, text=f"Log: {self.log_path}", style="Dim.TLabel").pack(side="right")

        feed_box = ttk.Frame(feed_outer)
        feed_box.pack(fill="both", expand=True)

        r_cols = ("time", "client", "source", "endpoint", "from", "process", "ua")
        self.req_tree = ttk.Treeview(feed_box, columns=r_cols, show="headings", height=11)
        r_cfg = [
            ("time", "Time", 80, "center"),
            ("client", "Client", 170, "w"),
            ("source", "Source", 65, "center"),
            ("endpoint", "Endpoint", 175, "w"),
            ("from", "IP:Port", 135, "w"),
            ("process", "Process / PID", 150, "w"),
            ("ua", "User-Agent / Info", 220, "w"),
        ]
        for col, text, w, anchor in r_cfg:
            self.req_tree.heading(col, text=text)
            self.req_tree.column(col, width=w, anchor=anchor, minwidth=50)

        self.req_tree.tag_configure("lan", foreground=AMBER)
        self.req_tree.tag_configure("hermes", foreground=PURPLE)
        self.req_tree.tag_configure("local", foreground=FG)

        r_scroll = ttk.Scrollbar(feed_box, orient="vertical", command=self.req_tree.yview)
        self.req_tree.configure(yscrollcommand=r_scroll.set)
        self.req_tree.pack(side="left", fill="both", expand=True)
        r_scroll.pack(side="right", fill="y")
        self.req_tree.bind("<<TreeviewSelect>>", self._on_select_request)

        # Details box
        self.detail_text = tk.Text(
            feed_outer,
            height=4,
            bg=SURFACE,
            fg=FG_DIM,
            insertbackground=FG,
            relief="flat",
            font=("Consolas", 9),
            wrap="word",
            padx=8,
            pady=6,
        )
        self.detail_text.pack(fill="x", pady=(6, 0))
        self.detail_text.insert("1.0", "Select a request row to inspect full headers, PID, and command line.")
        self.detail_text.configure(state="disabled")
        paned.add(feed_outer, weight=3)

    def _toggle_topmost(self) -> None:
        self.root.attributes("-topmost", bool(self.topmost_var.get()))

    def _toggle_pause(self) -> None:
        self.paused = not self.paused
        self.pause_btn.configure(text="Resume" if self.paused else "Pause")

    def _show_all_clients(self) -> None:
        self.selected_client_key = None
        for sel in self.clients_tree.selection():
            self.clients_tree.selection_remove(sel)
        self.feed_title.configure(text="Live Request Feed (All Clients)")
        self._rebuild_request_feed()

    def _clear_view(self) -> None:
        self.all_events.clear()
        self.clients.clear()
        self._row_to_event.clear()
        self.selected_client_key = None
        self.clients_tree.delete(*self.clients_tree.get_children())
        self.req_tree.delete(*self.req_tree.get_children())
        self._update_stats()

    def _load_existing(self) -> None:
        if not self.log_path.is_file():
            return
        try:
            with open(self.log_path, "r", encoding="utf-8", errors="replace") as f:
                lines = f.readlines()
                self.file_pos = f.tell()
            # Keep last 500 historical events so startup stays instant
            for line in lines[-500:]:
                self._ingest_line(line)
            self._refresh_clients_tree()
            self._rebuild_request_feed()
            self._update_stats()
        except OSError:
            pass

    def _ingest_line(self, line: str) -> dict | None:
        line = line.strip()
        if not line:
            return None
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            return None
        if not isinstance(ev, dict):
            return None

        label, source = classify_client(ev)
        ev["_label"] = label
        ev["_source"] = source
        ip = str(ev.get("ip") or "?")
        proc = str(ev.get("process") or "")
        pid = ev.get("pid")
        ckey = f"{source}|{label}|{ip}|{proc}"
        ev["_ckey"] = ckey

        st = self.clients.get(ckey)
        if st is None:
            st = ClientStats(key=ckey, label=label, source=source, ip=ip, process=proc, pid=pid)
            self.clients[ckey] = st
        st.count += 1
        st.last_ts = str(ev.get("ts") or "")
        st.last_path = str(ev.get("path") or "")
        st.pid = pid if pid is not None else st.pid
        if ev.get("user_agent"):
            st.user_agent = str(ev["user_agent"])
        if ev.get("cmdline"):
            st.cmdline = str(ev["cmdline"])
        st.events.append(ev)
        if len(st.events) > 500:
            st.events = st.events[-500:]

        self.all_events.append(ev)
        if len(self.all_events) > 1000:
            self.all_events = self.all_events[-1000:]
        return ev

    def _tag_for(self, ev_or_st) -> str:
        if isinstance(ev_or_st, ClientStats):
            src, lbl = ev_or_st.source, ev_or_st.label
        else:
            src, lbl = ev_or_st.get("_source", "local"), ev_or_st.get("_label", "")
        if src == "lan":
            return "lan"
        if "hermes" in lbl.lower():
            return "hermes"
        return "local"

    def _refresh_clients_tree(self) -> None:
        sel = self.selected_client_key
        self.clients_tree.delete(*self.clients_tree.get_children())
        ordered = sorted(self.clients.values(), key=lambda c: (c.last_ts, c.count), reverse=True)
        for st in ordered:
            proc_s = f"{st.process} (PID {st.pid})" if st.process and st.pid else (st.process or (f"PID {st.pid}" if st.pid else "-"))
            src_s = "LAN" if st.source == "lan" else "Local"
            self.clients_tree.insert(
                "",
                "end",
                iid=st.key,
                values=(st.label, src_s, st.ip, proc_s, st.count, st.last_ts, st.last_path),
                tags=(self._tag_for(st),),
            )
        if sel and self.clients_tree.exists(sel):
            self.clients_tree.selection_set(sel)

    def _insert_request_row(self, ev: dict, at_top: bool = True) -> None:
        if self.selected_client_key and ev.get("_ckey") != self.selected_client_key:
            return
        ip = str(ev.get("ip") or "?")
        port = ev.get("port")
        from_s = f"{ip}:{port}" if port else ip
        proc = str(ev.get("process") or "")
        pid = ev.get("pid")
        proc_s = f"{proc} ({pid})" if proc and pid else (proc or (f"PID {pid}" if pid else "-"))
        src_s = "LAN" if ev.get("_source") == "lan" else "Local"
        ua = str(ev.get("user_agent") or "")
        iid = self.req_tree.insert(
            "",
            0 if at_top else "end",
            values=(ev.get("ts", ""), ev.get("_label", ""), src_s, ev.get("path", ""), from_s, proc_s, ua[:90]),
            tags=(self._tag_for(ev),),
        )
        self._row_to_event[iid] = ev

    def _rebuild_request_feed(self) -> None:
        self.req_tree.delete(*self.req_tree.get_children())
        self._row_to_event.clear()
        for ev in reversed(self.all_events):
            self._insert_request_row(ev, at_top=False)

    def _update_stats(self) -> None:
        lan_reqs = sum(1 for e in self.all_events if e.get("_source") == "lan")
        self.stats_label.configure(
            text=f"{len(self.all_events)} requests · {len(self.clients)} clients · {lan_reqs} LAN"
        )

    def _on_select_client(self, _event=None) -> None:
        sel = self.clients_tree.selection()
        if not sel:
            return
        key = sel[0]
        self.selected_client_key = key
        st = self.clients.get(key)
        title = st.label if st else key
        self.feed_title.configure(text=f"Live Request Feed — Filtered: {title}")
        self._rebuild_request_feed()

    def _on_select_request(self, _event=None) -> None:
        sel = self.req_tree.selection()
        if not sel:
            return
        ev = self._row_to_event.get(sel[0])
        if not ev:
            return
        lines = [
            f"Time: {ev.get('ts', '')}   Method: {ev.get('method', 'POST')} {ev.get('path', '')}   From: {ev.get('ip', '?')}:{ev.get('port', '?')} ({ev.get('_source', '').upper()})",
            f"Client: {ev.get('_label', '')}   Process: {ev.get('process') or '-'} (PID {ev.get('pid') or '-'})",
            f"User-Agent: {ev.get('user_agent') or '-'}",
        ]
        extras = []
        for k in ("origin", "referer", "x_forwarded_for", "x_title"):
            if ev.get(k):
                extras.append(f"{k}={ev[k]}")
        if extras:
            lines.append("Headers: " + " | ".join(extras))
        if ev.get("cmdline"):
            lines.append(f"Command: {ev['cmdline']}")
        self.detail_text.configure(state="normal")
        self.detail_text.delete("1.0", "end")
        self.detail_text.insert("1.0", "\n".join(lines))
        self.detail_text.configure(state="disabled")

    def _check_server_health(self) -> None:
        now = time.monotonic()
        if now - self._last_health_check < (HEALTH_MS / 1000.0):
            return
        self._last_health_check = now
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/v1/models", timeout=0.6) as r:
                data = json.loads(r.read().decode("utf-8", errors="replace"))
                model_id = (data.get("data") or [{}])[0].get("id", "ready")
                self.status_badge.configure(text=f"  ONLINE · :{self.port} ({model_id})  ", bg="#103628", fg=GREEN)
        except Exception:
            self.status_badge.configure(text=f"  WAITING · :{self.port}  ", bg=SURFACE_ALT, fg=FG_DIM)

    def _schedule_poll(self) -> None:
        self._poll()
        self.root.after(POLL_MS, self._schedule_poll)

    def _poll(self) -> None:
        self._check_server_health()
        if self.paused:
            return
        if not self.log_path.is_file():
            return
        try:
            size = self.log_path.stat().st_size
            if size < self.file_pos:
                # File was truncated or rotated
                self.file_pos = 0
            if size > self.file_pos:
                added = []
                with open(self.log_path, "r", encoding="utf-8", errors="replace") as f:
                    f.seek(self.file_pos)
                    for line in f:
                        ev = self._ingest_line(line)
                        if ev is not None:
                            added.append(ev)
                    self.file_pos = f.tell()
                if added:
                    self._refresh_clients_tree()
                    for ev in added:
                        self._insert_request_row(ev, at_top=True)
                    self._update_stats()
        except OSError:
            pass


def main() -> int:
    log_path = Path(os.environ.get("STRATA_REQUEST_LOG", str(DEFAULT_LOG_PATH)))
    port = int(os.environ.get("STRATA_MONITOR_PORT", str(DEFAULT_PORT)))
    for i, arg in enumerate(sys.argv[1:]):
        if arg == "--log" and i + 2 < len(sys.argv):
            log_path = Path(sys.argv[i + 2])
        elif arg == "--port" and i + 2 < len(sys.argv):
            port = int(sys.argv[i + 2])

    mutex = acquire_single_instance_mutex()
    if mutex is None:
        # Already open — avoid spawning duplicate windows
        return 0

    root = tk.Tk()
    StrataMonitorApp(root, log_path=log_path, port=port)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
