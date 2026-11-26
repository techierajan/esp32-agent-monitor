import json
import os
import shutil
import signal
import subprocess
import threading
import time
from datetime import datetime
from tkinter import filedialog

import customtkinter as ctk
import psutil
import serial
import serial.tools.list_ports

# --- Theme & Serial Config ---
ctk.set_appearance_mode("Dark")
ctk.set_default_color_theme("blue")

BAUD_RATE = 115200


class DevinCLIBridgeApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title("Devin CLI × NM-CYD-C5 Bridge (No-Admin Mode)")
        self.geometry("960x660")
        self.minsize(860, 580)

        # Serial & Subprocess State
        self.ser = None
        self.running = False
        self.reader_thread = None
        self.telemetry_thread = None
        self.active_proc = None
        self.current_agent_state = "IDLE"
        self.active_mode = "SMART"

        # Auto-detect devin binary & default workspace
        detected_bin = shutil.which("devin") or os.path.expanduser("~/.local/bin/devin")
        self.devin_bin_var = ctk.StringVar(value=detected_bin)
        self.workspace_var = ctk.StringVar(value=os.path.expanduser("~"))

        # CYD Button ID -> Devin CLI Arguments
        # Adjust flags to match your installed Devin CLI version
        self.action_map = {
            "BTN_PLAN": {
                "label": "Plan Mode",
                "args": ["--permission-mode", "plan", "--continue"],
                "state": "PLANNING",
                "mode": "PLAN",
            },
            "BTN_SMART": {
                "label": "Smart Mode",
                "args": ["--permission-mode", "smart", "--continue"],
                "state": "CODING",
                "mode": "SMART",
            },
            "BTN_BYPASS": {
                "label": "Bypass Mode",
                "args": ["--permission-mode", "bypass", "--continue"],
                "state": "AUTONOMOUS",
                "mode": "BYPASS",
            },
            "BTN_COMPACT": {
                "label": "Compact Ctx",
                "args": ["--continue", "-p", "/compact"],
                "state": "COMPACTING",
                "mode": "SMART",
            },
            "BTN_TEST": {
                "label": "Run & Fix Tests",
                "args": ["--permission-mode", "smart", "-p", "Run the test suite and fix any failures."],
                "state": "TESTING",
                "mode": "SMART",
            },
            "BTN_REVIEW": {
                "label": "Review Diff",
                "args": ["--permission-mode", "plan", "-p", "Review uncommitted git changes for bugs."],
                "state": "REVIEWING",
                "mode": "PLAN",
            },
            "BTN_STATUS": {
                "label": "Git + Task Status",
                "args": ["--continue", "-p", "Summarize current repo status and next steps."],
                "state": "STATUS",
                "mode": "PLAN",
            },
            "BTN_STOP": {
                "label": "Stop Active CLI",
                "args": None,  # Special handler: terminates active subprocess
                "state": "STOPPED",
                "mode": "IDLE",
            },
        }

        self._build_ui()
        self.refresh_ports()

    def _build_ui(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # ================= LEFT SIDEBAR =================
        self.sidebar = ctk.CTkFrame(self, width=270, corner_radius=0)
        self.sidebar.grid(row=0, column=0, sticky="nsew")
        self.sidebar.grid_rowconfigure(11, weight=1)

        ctk.CTkLabel(
            self.sidebar, text="DEVIN CLI × CYD-C5", font=ctk.CTkFont(size=19, weight="bold")
        ).grid(row=0, column=0, padx=20, pady=(22, 2), sticky="w")

        ctk.CTkLabel(
            self.sidebar, text="User-Space Bridge (No Accessibility)", text_color="#10B981", font=ctk.CTkFont(size=12)
        ).grid(row=1, column=0, padx=20, pady=(0, 16), sticky="w")

        # Serial Port Selector
        ctk.CTkLabel(self.sidebar, text="USB-UART Port:", font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=2, column=0, padx=20, pady=(4, 2), sticky="w"
        )
        self.port_var = ctk.StringVar(value="Scanning...")
        self.port_menu = ctk.CTkOptionMenu(self.sidebar, variable=self.port_var, values=["Scanning..."], width=230)
        self.port_menu.grid(row=3, column=0, padx=20, pady=(0, 6))

        ctk.CTkButton(
            self.sidebar, text="Refresh Ports", fg_color="gray25", hover_color="gray35", width=230, command=self.refresh_ports
        ).grid(row=4, column=0, padx=20, pady=(0, 10))

        self.connect_btn = ctk.CTkButton(
            self.sidebar, text="Connect Wired Bridge", fg_color="#10B981", hover_color="#059669",
            font=ctk.CTkFont(weight="bold"), width=230, command=self.toggle_connection
        )
        self.connect_btn.grid(row=5, column=0, padx=20, pady=(0, 18))

        # Workspace Folder Picker
        ctk.CTkLabel(self.sidebar, text="Target Project Workspace:", font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=6, column=0, padx=20, pady=(4, 2), sticky="w"
        )
        self.ws_entry = ctk.CTkEntry(self.sidebar, textvariable=self.workspace_var, width=230, font=ctk.CTkFont(size=11))
        self.ws_entry.grid(row=7, column=0, padx=20, pady=(0, 6))

        ctk.CTkButton(
            self.sidebar, text="Choose Workspace Folder...", fg_color="gray25", hover_color="gray35",
            width=230, command=self.browse_workspace
        ).grid(row=8, column=0, padx=20, pady=(0, 14))

        # Devin CLI Binary Path
        ctk.CTkLabel(self.sidebar, text="Devin CLI Binary Path:", font=ctk.CTkFont(size=12, weight="bold")).grid(
            row=9, column=0, padx=20, pady=(4, 2), sticky="w"
        )
        self.bin_entry = ctk.CTkEntry(self.sidebar, textvariable=self.devin_bin_var, width=230, font=ctk.CTkFont(size=11))
        self.bin_entry.grid(row=10, column=0, padx=20, pady=(0, 10))

        # Connection Badge
        self.status_badge = ctk.CTkLabel(
            self.sidebar, text="● DISCONNECTED", text_color="#EF4444", font=ctk.CTkFont(size=13, weight="bold")
        )
        self.status_badge.grid(row=12, column=0, padx=20, pady=18, sticky="sw")

        # ================= MAIN CONTENT =================
        self.main = ctk.CTkFrame(self, fg_color="transparent")
        self.main.grid(row=0, column=1, padx=20, pady=20, sticky="nsew")
        self.main.grid_columnconfigure(0, weight=1)
        self.main.grid_rowconfigure(2, weight=1)

        # --- Top Telemetry Bar ---
        self.telemetry_card = ctk.CTkFrame(self.main, corner_radius=12)
        self.telemetry_card.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        self.telemetry_card.grid_columnconfigure((0, 1, 2), weight=1)

        self.state_lbl = ctk.CTkLabel(
            self.telemetry_card, text="AGENT STATE: IDLE", font=ctk.CTkFont(size=14, weight="bold"), text_color="#38BDF8"
        )
        self.state_lbl.grid(row=0, column=0, padx=16, pady=14, sticky="w")

        self.mode_lbl = ctk.CTkLabel(
            self.telemetry_card, text="MODE: SMART", font=ctk.CTkFont(size=14, weight="bold"), text_color="#A78BFA"
        )
        self.mode_lbl.grid(row=0, column=1, padx=16, pady=14)

        self.sys_lbl = ctk.CTkLabel(
            self.telemetry_card, text="CPU: --% | RAM: --%", font=ctk.CTkFont(size=13), text_color="gray75"
        )
        self.sys_lbl.grid(row=0, column=2, padx=16, pady=14, sticky="e")

        # --- Virtual CYD Deck ---
        self.deck_card = ctk.CTkFrame(self.main, corner_radius=12)
        self.deck_card.grid(row=1, column=0, sticky="ew", pady=(0, 14))
        self.deck_card.grid_columnconfigure((0, 1, 2, 3), weight=1)

        ctk.CTkLabel(
            self.deck_card, text="NM-CYD-C5 Hardware Deck (Tap CYD screen or click below to trigger Devin CLI)",
            font=ctk.CTkFont(size=13, weight="bold"), text_color="gray80"
        ).grid(row=0, column=0, columnspan=4, padx=16, pady=(12, 8), sticky="w")

        btn_colors = ["#2563EB", "#7C3AED", "#D97706", "#0D9488", "#0284C7", "#4F46E5", "#16A34A", "#DC2626"]
        for idx, (cmd_id, cfg) in enumerate(self.action_map.items()):
            r = 1 + (idx // 4)
            c = idx % 4
            subtitle = "Kill Subprocess" if cfg["args"] is None else " ".join(cfg["args"][:2])
            btn = ctk.CTkButton(
                self.deck_card,
                text=f"{cfg['label']}\n({subtitle})",
                height=58,
                corner_radius=10,
                fg_color=btn_colors[idx % len(btn_colors)],
                font=ctk.CTkFont(size=12, weight="bold"),
                command=lambda cid=cmd_id: self.execute_cli_action(cid, source="GUI_CLICK")
            )
            btn.grid(row=r, column=c, padx=10, pady=(4, 14), sticky="ew")

        # --- Console & Prompt Bar ---
        self.log_card = ctk.CTkFrame(self.main, corner_radius=12)
        self.log_card.grid(row=2, column=0, sticky="nsew")
        self.log_card.grid_columnconfigure(0, weight=1)
        self.log_card.grid_rowconfigure(1, weight=1)

        header_frame = ctk.CTkFrame(self.log_card, fg_color="transparent")
        header_frame.grid(row=0, column=0, padx=16, pady=(10, 4), sticky="ew")
        header_frame.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            header_frame, text="Live Two-Way Serial & Devin CLI Output Stream",
            font=ctk.CTkFont(size=13, weight="bold")
        ).grid(row=0, column=0, sticky="w")

        ctk.CTkButton(
            header_frame, text="Clear Log", width=75, height=24, fg_color="gray25", command=self.clear_log
        ).grid(row=0, column=1, sticky="e")

        self.log_box = ctk.CTkTextbox(self.log_card, font=ctk.CTkFont(family="Menlo", size=12), wrap="word")
        self.log_box.grid(row=1, column=0, padx=14, pady=(4, 10), sticky="nsew")

        # Direct Prompt Runner
        prompt_frame = ctk.CTkFrame(self.log_card, fg_color="transparent")
        prompt_frame.grid(row=2, column=0, padx=14, pady=(0, 12), sticky="ew")
        prompt_frame.grid_columnconfigure(0, weight=1)

        self.prompt_entry = ctk.CTkEntry(
            prompt_frame, placeholder_text="Run a direct Devin CLI prompt in workspace (or push via CYD)..."
        )
        self.prompt_entry.grid(row=0, column=0, padx=(0, 8), sticky="ew")
        self.prompt_entry.bind("<Return>", lambda e: self.run_custom_prompt())

        ctk.CTkButton(
            prompt_frame, text="Run Prompt", width=110, command=self.run_custom_prompt
        ).grid(row=0, column=1)

    # ================= WORKSPACE & PORT HELPERS =================
    def browse_workspace(self):
        folder = filedialog.askdirectory(initialdir=self.workspace_var.get())
        if folder:
            self.workspace_var.set(folder)
            self.log(f"[SYS] Workspace set to: {folder}")

    def refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports() if "cu." in p.device or "COM" in p.device]
        if not ports:
            ports = [p.device for p in serial.tools.list_ports.comports()] or ["No USB Serial Ports Found"]
        self.port_menu.configure(values=ports)
        preferred = next((p for p in ports if "usbserial" in p.lower() or "usbmodem" in p.lower()), ports[0])
        self.port_var.set(preferred)

    def toggle_connection(self):
        if self.running:
            self.disconnect()
        else:
            self.connect()

    def connect(self):
        port = self.port_var.get()
        if "No USB" in port:
            self.log("[ERR] No valid serial port selected.")
            return
        try:
            self.ser = serial.Serial(port, BAUD_RATE, timeout=0.2)
            time.sleep(1.5)
            self.running = True
            self.connect_btn.configure(text="Disconnect Bridge", fg_color="#EF4444", hover_color="#DC2626")
            self.status_badge.configure(text=f"● CONNECTED ({os.path.basename(port)})", text_color="#10B981")
            self.log(f"[SYS] Connected to NM-CYD-C5 on {port} @ {BAUD_RATE} baud.")

            self.reader_thread = threading.Thread(target=self._serial_read_loop, daemon=True)
            self.reader_thread.start()

            self.telemetry_thread = threading.Thread(target=self._telemetry_loop, daemon=True)
            self.telemetry_thread.start()

            self.send_to_cyd({"type": "SYNC", "state": self.current_agent_state, "mode": self.active_mode, "msg": "CLI Ready"})
        except Exception as e:
            self.log(f"[ERR] Failed to open {port}: {e}")

    def disconnect(self):
        self.running = False
        if self.ser and self.ser.is_open:
            try:
                self.send_to_cyd({"type": "SYNC", "state": "OFFLINE", "msg": "Host Disconnected"})
                self.ser.close()
            except Exception:
                pass
        self.connect_btn.configure(text="Connect Wired Bridge", fg_color="#10B981", hover_color="#059669")
        self.status_badge.configure(text="● DISCONNECTED", text_color="#EF4444")
        self.log("[SYS] Disconnected.")

    def send_to_cyd(self, payload: dict):
        if self.ser and self.ser.is_open:
            try:
                raw = json.dumps(payload, separators=(",", ":")) + "\n"
                self.ser.write(raw.encode("utf-8"))
            except Exception as e:
                self.log(f"[ERR TX] {e}")

    def _serial_read_loop(self):
        while self.running and self.ser and self.ser.is_open:
            try:
                if self.ser.in_waiting:
                    line = self.ser.readline().decode("utf-8", errors="ignore").strip()
                    if line:
                        self.after(0, self.log, f"[RX ← CYD] {line}")
                        self._handle_incoming_cyd(line)
            except Exception as e:
                self.after(0, self.log, f"[ERR RX] {e}")
                time.sleep(0.5)
            time.sleep(0.02)

    def _telemetry_loop(self):
        while self.running:
            cpu = int(psutil.cpu_percent(interval=None))
            ram = int(psutil.virtual_memory().percent)
            self.after(0, self.sys_lbl.configure, {"text": f"CPU: {cpu}% | RAM: {ram}%"})
            self.send_to_cyd({
                "type": "TELEM",
                "state": self.current_agent_state,
                "mode": self.active_mode,
                "cpu": cpu,
                "ram": ram,
            })
            time.sleep(3.0)

    def _handle_incoming_cyd(self, line: str):
        try:
            data = json.loads(line)
            cmd = data.get("cmd")
            if cmd in self.action_map:
                self.after(0, self.execute_cli_action, cmd, "CYD_TOUCH")
            elif cmd == "PROMPT" and "text" in data:
                self.after(0, self._spawn_devin_cli, ["--permission-mode", "smart", "-p", data["text"]], "RUNNING", "SMART", "CYD_PROMPT")
        except json.JSONDecodeError:
            pass

    # ================= DEVIN CLI SUBPROCESS EXECUTION =================
    def execute_cli_action(self, cmd_id: str, source: str = "CYD"):
        action = self.action_map.get(cmd_id)
        if not action:
            return

        if cmd_id == "BTN_STOP":
            self.stop_active_subprocess()
            return

        self._spawn_devin_cli(action["args"], action["state"], action["mode"], f"{source}:{action['label']}")

    def run_custom_prompt(self):
        text = self.prompt_entry.get().strip()
        if not text:
            return
        self.prompt_entry.delete(0, "end")
        self._spawn_devin_cli(["--permission-mode", "smart", "-p", text], "RUNNING", "SMART", "GUI_PROMPT")

    def stop_active_subprocess(self):
        if self.active_proc and self.active_proc.poll() is None:
            self.active_proc.send_signal(signal.SIGINT)
            self.log("[CLI] Sent SIGINT to active Devin CLI task.")
        else:
            self.log("[CLI] No active Devin CLI subprocess running.")
        self._update_state("STOPPED", self.active_mode, "Task Stopped")

    def _spawn_devin_cli(self, args: list, new_state: str, new_mode: str, label: str):
        devin_bin = self.devin_bin_var.get().strip()
        workspace = os.path.expanduser(self.workspace_var.get().strip())

        if not os.path.isdir(workspace):
            self.log(f"[ERR] Workspace folder does not exist: {workspace}")
            return

        if self.active_proc and self.active_proc.poll() is None:
            self.log("[WARN] A Devin CLI task is already running. Tap 'Stop Active CLI' first.")
            return

        full_cmd = [devin_bin] + args
        self.log(f"[CLI EXEC ({label})] {' '.join(full_cmd)}")
        self._update_state(new_state, new_mode, label)

        def runner():
            try:
                self.active_proc = subprocess.Popen(
                    full_cmd,
                    cwd=workspace,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                for out_line in self.active_proc.stdout:
                    clean = out_line.rstrip()
                    if clean:
                        self.after(0, self.log, f"[DEVIN] {clean}")

                code = self.active_proc.wait()
                final_state = "IDLE" if code == 0 else "ERROR"
                self.after(0, self._update_state, final_state, new_mode, f"Exit {code}")
                self.after(0, self.log, f"[CLI DONE] Process exited with code {code}")
            except FileNotFoundError:
                self.after(0, self.log, f"[ERR] Devin binary not found at '{devin_bin}'. Check path in sidebar.")
                self.after(0, self._update_state, "ERROR", new_mode, "Missing CLI")
            except Exception as e:
                self.after(0, self.log, f"[ERR CLI] {e}")
                self.after(0, self._update_state, "ERROR", new_mode, "CLI Error")

        threading.Thread(target=runner, daemon=True).start()

    def _update_state(self, state: str, mode: str, msg: str = ""):
        self.current_agent_state = state
        self.active_mode = mode
        self.state_lbl.configure(text=f"AGENT STATE: {state}")
        self.mode_lbl.configure(text=f"MODE: {mode}")
        self.send_to_cyd({"type": "ACK", "state": state, "mode": mode, "msg": msg[:32]})

    def log(self, text: str):
        ts = datetime.now().strftime("%H:%M:%S")
        self.log_box.insert("end", f"[{ts}] {text}\n")
        self.log_box.see("end")

    def clear_log(self):
        self.log_box.delete("1.0", "end")


if __name__ == "__main__":
    app = DevinCLIBridgeApp()
    app.mainloop()
