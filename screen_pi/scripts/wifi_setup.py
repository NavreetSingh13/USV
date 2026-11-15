#!/usr/bin/env python3
"""Touch-friendly Wi-Fi onboarding for the USV Pis.

The operator should never need a terminal to get a Pi onto the boat's Wi-Fi.
This window lists the visible networks, asks for a password, and hands the
work to NetworkManager (``nmcli``). It also shows the addresses the Pi can be
reached on, including its mDNS name, so the other Pi and a laptop can find it
without reading an IP off a monitor.

Run it from the desktop shortcut installed by ``scripts/install_autostart.sh``.
If NetworkManager is not installed, the window explains the alternative rather
than failing silently.
"""

from __future__ import annotations

import shutil
import socket
import subprocess
import sys
import tkinter as tk
from collections.abc import Callable
from tkinter import messagebox, ttk


def _run(args: list[str], timeout: float = 25.0) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    output = (completed.stdout or "") + (completed.stderr or "")
    return completed.returncode, output.strip()


def _nmcli_available() -> bool:
    return shutil.which("nmcli") is not None


def list_networks() -> list[tuple[str, int, str]]:
    """Visible SSIDs as ``(ssid, signal, security)``, strongest first."""
    code, out = _run(
        ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list"]
    )
    if code != 0:
        return []
    found: dict[str, tuple[str, int, str]] = {}
    for line in out.splitlines():
        parts = line.split(":")
        if len(parts) < 3:
            continue
        ssid, signal_text, security = parts[0], parts[1], ":".join(parts[2:])
        if not ssid:
            continue
        try:
            signal = int(signal_text)
        except ValueError:
            signal = 0
        if ssid not in found or signal > found[ssid][1]:
            found[ssid] = (ssid, signal, security or "open")
    return sorted(found.values(), key=lambda item: item[1], reverse=True)


def active_connection() -> str:
    code, out = _run(["nmcli", "-t", "-f", "NAME,DEVICE,STATE", "connection", "show", "--active"])
    if code != 0:
        return ""
    lines = [line for line in out.splitlines() if line.strip()]
    return "\n".join(lines)


def addresses() -> str:
    """The Pi's IPv4 addresses plus its mDNS name."""
    lines: list[str] = []
    try:
        host = socket.gethostname()
        lines.append(f"Hostname: {host}.local")
    except OSError:
        pass
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
        seen: list[str] = []
        for info in infos:
            ip = info[4][0]
            if ip not in seen and not ip.startswith("127."):
                seen.append(ip)
        if seen:
            lines.append("Addresses: " + ", ".join(seen))
    except OSError:
        pass
    return "\n".join(lines) or "No network address yet."


class WifiSetup(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("USV Wi-Fi Setup")
        self.configure(background="#101418")
        self.geometry("720x560")
        self.minsize(600, 460)

        self._password = tk.StringVar()
        self._status = tk.StringVar(value="Select the boat's Wi-Fi network.")
        self._networks: list[tuple[str, int, str]] = []

        self._build()
        if not _nmcli_available():
            self._status.set(
                "NetworkManager (nmcli) is not installed. Use raspi-config, or "
                "configure Wi-Fi in Raspberry Pi Imager when writing the card."
            )
            self.connect_button.configure(state=tk.DISABLED)
        else:
            self.refresh()

    def _build(self) -> None:
        bg, panel, text, label = "#101418", "#181d23", "#e8edf2", "#9aa4ae"
        self.option_add("*Font", ("DejaVu Sans", 12))

        header = tk.Label(
            self,
            text="Connect this Pi to Wi-Fi",
            font=("DejaVu Sans", 20, "bold"),
            background=bg,
            foreground=text,
            anchor="w",
        )
        header.pack(fill=tk.X, padx=16, pady=(14, 4))

        body = tk.Frame(self, background=bg)
        body.pack(fill=tk.BOTH, expand=True, padx=16, pady=4)

        columns = ("ssid", "signal", "security")
        self.tree = ttk.Treeview(body, columns=columns, show="headings", height=9)
        self.tree.heading("ssid", text="Network")
        self.tree.heading("signal", text="Signal")
        self.tree.heading("security", text="Security")
        self.tree.column("ssid", width=320, anchor="w")
        self.tree.column("signal", width=90, anchor="center")
        self.tree.column("security", width=150, anchor="center")
        self.tree.pack(fill=tk.BOTH, expand=True, side=tk.LEFT)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-Button-1>", lambda _e: self.connect())

        scroll = ttk.Scrollbar(body, orient=tk.VERTICAL, command=self.tree.yview)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.configure(yscrollcommand=scroll.set)

        form = tk.Frame(self, background=bg)
        form.pack(fill=tk.X, padx=16, pady=6)
        tk.Label(
            form,
            text="Password",
            background=bg,
            foreground=label,
        ).pack(side=tk.LEFT)
        self.password_entry = tk.Entry(
            form,
            textvariable=self._password,
            show="\u2022",
            background=panel,
            foreground=text,
            insertbackground=text,
            relief=tk.FLAT,
        )
        self.password_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 8))
        self.password_entry.bind("<Return>", lambda _e: self.connect())

        buttons = tk.Frame(self, background=bg)
        buttons.pack(fill=tk.X, padx=16, pady=6)
        self.refresh_button = self._button(buttons, "REFRESH", self.refresh, "#1d2229")
        self.connect_button = self._button(buttons, "CONNECT", self.connect, "#1b7f3b")
        self.disconnect_button = self._button(
            buttons, "DISCONNECT", self.disconnect, "#a06000"
        )
        self._button(buttons, "QUIT", self.destroy, "#1d2229")

        info = tk.Label(
            self,
            text=addresses(),
            justify=tk.LEFT,
            anchor="w",
            background=panel,
            foreground=text,
            padx=10,
            pady=8,
        )
        info.pack(fill=tk.X, padx=16, pady=(4, 0))

        tk.Label(
            self,
            textvariable=self._status,
            justify=tk.LEFT,
            anchor="w",
            wraplength=680,
            background=bg,
            foreground=label,
            padx=16,
            pady=8,
        ).pack(fill=tk.X)

        tk.Label(
            self,
            text="Tip: both Pis can be reached as usv-boat.local and "
            "usv-screen.local on the same network — no IP needed.",
            justify=tk.LEFT,
            anchor="w",
            wraplength=680,
            background=bg,
            foreground=label,
            padx=16,
            pady=(0, 12),
        ).pack(fill=tk.X)

    def _button(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], None],
        colour: str,
    ) -> tk.Button:
        button = tk.Button(
            parent,
            text=text,
            command=command,
            font=("DejaVu Sans", 12, "bold"),
            background=colour,
            activebackground=colour,
            foreground="#ffffff",
            relief=tk.FLAT,
            bd=0,
            padx=14,
            pady=9,
        )
        button.pack(side=tk.LEFT, padx=(0, 8))
        return button

    def _on_select(self, _event: object = None) -> None:
        selected = self.tree.selection()
        if not selected:
            return
        values = self.tree.item(selected[0], "values")
        if values:
            self._status.set(f"Selected {values[0]}. Enter its password, then CONNECT.")
            self.password_entry.focus_set()

    def refresh(self) -> None:
        self._status.set("Scanning…")
        self.update_idletasks()
        self._networks = list_networks()
        for item in self.tree.get_children():
            self.tree.delete(item)
        for ssid, signal, security in self._networks:
            self.tree.insert("", tk.END, values=(ssid, f"{signal}%", security))
        current = active_connection()
        if self._networks:
            self._status.set(
                f"{len(self._networks)} network(s) found."
                + (f" Active: {current}" if current else "")
            )
        else:
            self._status.set(
                "No networks found. Check the Wi-Fi adapter, or use the desktop "
                "network menu."
            )

    def connect(self) -> None:
        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo(
                "Choose a network", "Select a Wi-Fi network first.", parent=self
            )
            return
        values = self.tree.item(selected[0], "values")
        if not values:
            return
        ssid, _signal, security = values[0], values[1], values[2]
        password = self._password.get()
        if security.lower() != "open" and not password:
            messagebox.showinfo(
                "Password needed",
                f"{ssid} is secured. Enter its password first.",
                parent=self,
            )
            self.password_entry.focus_set()
            return

        args = ["nmcli", "device", "wifi", "connect", ssid]
        if password:
            args += ["password", password]
        self._status.set(f"Connecting to {ssid}…")
        self.update_idletasks()
        code, output = _run(args, timeout=45.0)
        if code == 0:
            self._password.set("")
            self._status.set(f"Connected to {ssid}.")
            messagebox.showinfo(
                "Connected",
                f"This Pi is now on {ssid}.\n\n{addresses()}",
                parent=self,
            )
            self.refresh()
        else:
            self._status.set(f"Could not connect to {ssid}: {output}")
            messagebox.showerror(
                "Connection failed",
                f"Could not join {ssid}.\n\n{output}",
                parent=self,
            )

    def disconnect(self) -> None:
        current = active_connection().splitlines()
        if not current:
            self._status.set("There is no active connection to drop.")
            return
        name = current[0].split(":", 1)[0]
        code, output = _run(["nmcli", "connection", "down", "id", name])
        if code == 0:
            self._status.set(f"Disconnected from {name}.")
        else:
            self._status.set(f"Disconnect failed: {output}")
        self.refresh()


def main() -> int:
    if sys.platform.startswith("linux") and not _nmcli_available():
        # Still open the window: it explains what to do instead of exiting to a
        # terminal the operator may not have.
        pass
    app = WifiSetup()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
