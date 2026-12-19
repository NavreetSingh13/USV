#!/usr/bin/env python3
"""USV Wi-Fi Setup: NetworkManager-based Wi-Fi onboarding for Raspberry Pi.

Supports DHCP and per-network static IPv4 profiles. Only use Static IPv4 when
the network administrator has approved the address and confirmed it is unused.
Keep managed networks such as IIT Wi-Fi on DHCP unless IIT IT approves otherwise.
"""
from __future__ import annotations

import ipaddress
import shutil
import socket
import subprocess
import tkinter as tk
from tkinter import messagebox, ttk

WIFI_DEVICE = "wlan0"


def run(args: list[str], timeout: float = 30) -> tuple[int, str]:
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def split_nmcli(line: str) -> list[str]:
    """Split nmcli terse output on unescaped colons."""
    result, field, escaped = [], [], False
    for char in line:
        if escaped:
            field.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            result.append("".join(field))
            field = []
        else:
            field.append(char)
    if escaped:
        field.append("\\")
    result.append("".join(field))
    return result


def scan_networks() -> list[tuple[str, int, str]]:
    run(["nmcli", "device", "wifi", "rescan"], timeout=20)
    rc, out = run([
        "nmcli", "--terse", "--escape", "yes", "-f", "SSID,SIGNAL,SECURITY",
        "device", "wifi", "list"
    ])
    if rc:
        return []
    found: dict[str, tuple[str, int, str]] = {}
    for line in out.splitlines():
        fields = split_nmcli(line)
        if len(fields) < 3 or not fields[0]:
            continue
        try:
            signal = int(fields[1])
        except ValueError:
            signal = 0
        item = (fields[0], signal, fields[2] or "open")
        if item[0] not in found or signal > found[item[0]][1]:
            found[item[0]] = item
    return sorted(found.values(), key=lambda x: x[1], reverse=True)


def active_profile() -> str:
    rc, out = run([
        "nmcli", "-g", "GENERAL.CONNECTION", "device", "show", WIFI_DEVICE
    ])
    value = out.splitlines()[0].strip() if rc == 0 and out else ""
    return "" if value in ("", "--") else value


def addresses_text() -> str:
    host = socket.gethostname()
    lines = [f"Hostname: {host}", f"mDNS name: {host}.local"]
    rc, out = run(["nmcli", "-g", "IP4.ADDRESS", "device", "show", WIFI_DEVICE])
    ips = [x.strip() for x in out.splitlines() if x.strip() and not x.startswith("127.")]
    lines.append("IPv4 address(es): " + (", ".join(ips) if rc == 0 and ips else "Not connected"))
    rc, gateway = run(["nmcli", "-g", "IP4.GATEWAY", "device", "show", WIFI_DEVICE])
    if rc == 0 and gateway.strip():
        lines.append("Gateway: " + gateway.strip().splitlines()[0])
    return "\n".join(lines)


def validate_static(address: str, gateway: str, dns: str) -> tuple[str, str, str]:
    try:
        interface = ipaddress.ip_interface(address.strip())
        gw = ipaddress.ip_address(gateway.strip())
    except ValueError as exc:
        raise ValueError(
            "Enter a valid IPv4 address/prefix (for example 192.168.1.20/24) "
            "and gateway (for example 192.168.1.1)."
        ) from exc
    if interface.version != 4 or gw.version != 4:
        raise ValueError("Only IPv4 settings are supported.")
    if gw not in interface.network or gw == interface.ip:
        raise ValueError("Gateway must be a different address in the same subnet.")
    dns_values = []
    for value in filter(None, (x.strip() for x in dns.split(","))):
        try:
            parsed = ipaddress.ip_address(value)
        except ValueError as exc:
            raise ValueError(f"Invalid DNS server: {value}") from exc
        if parsed.version != 4:
            raise ValueError("Only IPv4 DNS servers are supported.")
        dns_values.append(str(parsed))
    return str(interface), str(gw), ",".join(dns_values)


class WifiSetup(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("USV Wi-Fi Setup")
        self.geometry("820x740")
        self.minsize(680, 640)
        self.configure(bg="#101418")
        self.password = tk.StringVar()
        self.mode = tk.StringVar(value="auto")
        self.address = tk.StringVar()
        self.gateway = tk.StringVar()
        self.dns = tk.StringVar()
        self.status = tk.StringVar(value="Select a Wi-Fi network.")
        self._ip_widgets: list[tk.Widget] = []
        self._build()
        if not shutil.which("nmcli"):
            self.status.set("NetworkManager (nmcli) is not installed.")
            self.connect_btn.configure(state=tk.DISABLED)
            self.refresh_btn.configure(state=tk.DISABLED)
        else:
            self.refresh()

    def _build(self) -> None:
        bg, panel, fg, muted = "#101418", "#181d23", "#e8edf2", "#9aa4ae"
        tk.Label(self, text="Connect this Pi to Wi-Fi", font=("DejaVu Sans", 20, "bold"),
                 bg=bg, fg=fg, anchor="w").pack(fill="x", padx=16, pady=(14, 8))

        body = tk.Frame(self, bg=bg)
        body.pack(fill="both", expand=True, padx=16, pady=4)
        self.tree = ttk.Treeview(body, columns=("ssid", "signal", "security"),
                                 show="headings", height=8)
        for col, title, width, anchor in (
            ("ssid", "Network", 390, "w"),
            ("signal", "Signal", 100, "center"),
            ("security", "Security", 170, "center"),
        ):
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, anchor=anchor)
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.selected)
        self.tree.bind("<Double-Button-1>", lambda _e: self.connect())
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.tree.yview)
        scroll.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scroll.set)

        pw = tk.Frame(self, bg=bg)
        pw.pack(fill="x", padx=16, pady=7)
        tk.Label(pw, text="Password", bg=bg, fg=muted).pack(side="left")
        self.pw_entry = tk.Entry(pw, textvariable=self.password, show="â€¢",
                                 bg=panel, fg=fg, insertbackground=fg, relief="flat")
        self.pw_entry.pack(side="left", fill="x", expand=True, padx=10)
        self.pw_entry.bind("<Return>", lambda _e: self.connect())

        ipbox = tk.LabelFrame(self, text="IP configuration for selected Wi-Fi profile",
                              bg=bg, fg=fg, padx=10, pady=8)
        ipbox.pack(fill="x", padx=16, pady=6)
        modes = tk.Frame(ipbox, bg=bg)
        modes.pack(anchor="w")
        for label, value in (("Automatic (DHCP)", "auto"), ("Static IPv4", "manual")):
            tk.Radiobutton(modes, text=label, variable=self.mode, value=value,
                           command=self.update_fields, bg=bg, fg=fg, selectcolor=panel,
                           activebackground=bg, activeforeground=fg).pack(side="left", padx=(0, 18))

        fields = tk.Frame(ipbox, bg=bg)
        fields.pack(fill="x", pady=(8, 0))
        self.add_field(fields, "IP address/prefix", self.address, 0, "e.g. <IP>/<prefix>")
        self.add_field(fields, "Gateway", self.gateway, 1, "e.g. <gateway>")
        self.add_field(fields, "DNS servers", self.dns, 2, "Optional; comma-separated")
        tk.Label(ipbox, text=(
            "Warning: use Static IPv4 only when the network administrator has approved "
            "the address and confirmed it is unused. Keep IIT Wi-Fi on DHCP unless IIT IT "
            "provides an approved static configuration."
        ), bg=bg, fg="#e0b45b", justify="left", wraplength=760
        ).pack(fill="x", pady=(8, 0))

        buttons = tk.Frame(self, bg=bg)
        buttons.pack(fill="x", padx=16, pady=8)
        self.refresh_btn = self.button(buttons, "REFRESH", self.refresh, "#1d2229")
        self.connect_btn = self.button(buttons, "CONNECT", self.connect, "#1b7f3b")
        self.button(buttons, "DISCONNECT", self.disconnect, "#a06000")
        self.button(buttons, "QUIT", self.destroy, "#1d2229")

        self.address_label = tk.Label(self, text=addresses_text(), bg=panel, fg=fg,
                                      justify="left", anchor="w", padx=12, pady=10)
        self.address_label.pack(fill="x", padx=16, pady=(4, 0))
        tk.Label(self, textvariable=self.status, bg=bg, fg=muted, justify="left",
                 anchor="w", wraplength=780, padx=16, pady=8).pack(fill="x")
        tk.Label(self, text=(
            "The .local name requires working mDNS support on the local network."
        ), bg=bg, fg=muted, justify="left", anchor="w", padx=16, pady=(0, 12)
        ).pack(fill="x")
        self.update_fields()

    def add_field(self, parent: tk.Misc, label: str, variable: tk.StringVar,
                  row: int, hint: str) -> None:
        tk.Label(parent, text=label, bg="#101418", fg="#9aa4ae").grid(
            row=row, column=0, sticky="w", padx=(0, 10), pady=3)
        entry = tk.Entry(parent, textvariable=variable, bg="#181d23", fg="#e8edf2",
                         insertbackground="#e8edf2", relief="flat")
        entry.grid(row=row, column=1, sticky="ew", pady=3)
        self._ip_widgets.append(entry)
        tk.Label(parent, text=hint, bg="#101418", fg="#7f8a95").grid(
            row=row, column=2, sticky="w", padx=(10, 0), pady=3)
        parent.grid_columnconfigure(1, weight=1)

    def button(self, parent: tk.Misc, label: str, command, colour: str) -> tk.Button:
        btn = tk.Button(parent, text=label, command=command,
                        font=("DejaVu Sans", 11, "bold"), bg=colour,
                        activebackground=colour, fg="white", relief="flat",
                        bd=0, padx=14, pady=9)
        btn.pack(side="left", padx=(0, 8))
        return btn

    def update_fields(self) -> None:
        state = tk.NORMAL if self.mode.get() == "manual" else tk.DISABLED
        for widget in self._ip_widgets:
            widget.configure(state=state)

    def update_addresses(self) -> None:
        self.address_label.configure(text=addresses_text())

    def selected(self, _event=None) -> None:
        selection = self.tree.selection()
        if selection:
            ssid = self.tree.item(selection[0], "values")[0]
            self.status.set(f"Selected {ssid}. Enter password and IP mode, then CONNECT.")
            self.pw_entry.focus_set()

    def refresh(self) -> None:
        self.status.set("Scanning for Wi-Fi networksâ€¦")
        self.update_idletasks()
        for item in self.tree.get_children():
            self.tree.delete(item)
        networks = scan_networks()
        for ssid, signal, security in networks:
            self.tree.insert("", "end", values=(ssid, f"{signal}%", security))
        self.status.set(f"{len(networks)} network(s) found." if networks else
                        "No networks found. Check Wi-Fi adapter or desktop network menu.")
        self.update_addresses()

    def connect(self) -> None:
        selection = self.tree.selection()
        if not selection:
            messagebox.showinfo("Choose a network", "Select a Wi-Fi network first.", parent=self)
            return
        ssid, _signal, security = self.tree.item(selection[0], "values")
        password = self.password.get()
        if security.lower() != "open" and not password:
            messagebox.showinfo("Password needed", f"Enter the password for {ssid}.", parent=self)
            self.pw_entry.focus_set()
            return

        static = None
        if self.mode.get() == "manual":
            try:
                static = validate_static(self.address.get(), self.gateway.get(), self.dns.get())
            except ValueError as exc:
                messagebox.showerror("Invalid static configuration", str(exc), parent=self)
                return
            if not messagebox.askyesno(
                "Confirm static IP",
                "Use this only if the network administrator approved this address "
                "and confirmed it is unused.\n\n"
                f"IP: {static[0]}\nGateway: {static[1]}\nDNS: {static[2] or '(automatic)'}\n\nContinue?",
                parent=self,
            ):
                return

        self.connect_btn.configure(state=tk.DISABLED)
        self.status.set(f"Connecting to {ssid}â€¦")
        self.update_idletasks()
        args = ["nmcli", "--wait", "35", "device", "wifi", "connect", ssid]
        if password:
            args += ["password", password]
        rc, output = run(args, timeout=45)
        self.password.set("")
        if rc:
            self.connect_btn.configure(state=tk.NORMAL)
            self.status.set(f"Connection failed: {output}")
            messagebox.showerror("Connection failed", output, parent=self)
            return

        profile = active_profile()
        if not profile:
            self.connect_btn.configure(state=tk.NORMAL)
            self.status.set("Connected, but could not identify active NetworkManager profile.")
            self.update_addresses()
            return

        if static is None:
            # Preserve DHCP for this profile, e.g. managed IIT Wi-Fi.
            rc, output = run(["nmcli", "connection", "modify", "id", profile,
                              "ipv4.method", "auto"])
        else:
            address, gateway, dns = static
            args = ["nmcli", "connection", "modify", "id", profile,
                    "ipv4.method", "manual",
                    "ipv4.addresses", address,
                    "ipv4.gateway", gateway]
            args += ["ipv4.dns", dns if dns else ""]
            args += ["ipv4.ignore-auto-dns", "yes" if dns else "no"]
            rc, output = run(args)

        if rc:
            self.connect_btn.configure(state=tk.NORMAL)
            self.status.set(f"Connected, but profile update failed: {output}")
            messagebox.showerror("Profile update failed", output, parent=self)
            self.update_addresses()
            return

        self.status.set("Applying IP profile; network may briefly reconnectâ€¦")
        self.update_idletasks()
        rc, output = run(["nmcli", "--wait", "30", "connection", "up", "id", profile],
                         timeout=40)
        self.connect_btn.configure(state=tk.NORMAL)
        self.update_addresses()
        if rc:
            self.status.set(f"Profile saved, but reconnect failed: {output}")
            messagebox.showwarning("Reconnect issue", output, parent=self)
            return

        self.status.set(f"Connected to {ssid}.\n{addresses_text()}")
        messagebox.showinfo("Connected", f"Connected to {ssid}.\n\n{addresses_text()}",
                            parent=self)
        self.refresh()

    def disconnect(self) -> None:
        rc, output = run(["nmcli", "device", "disconnect", WIFI_DEVICE])
        self.status.set(f"Disconnected {WIFI_DEVICE}." if rc == 0 else
                        f"Disconnect failed: {output}")
        self.update_addresses()


def main() -> int:
    app = WifiSetup()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
