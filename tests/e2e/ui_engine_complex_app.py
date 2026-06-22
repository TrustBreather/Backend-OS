"""
Complex multi-control target app for UI engine generality E2E tests.

Simulates a realistic multi-tab settings/form UI with:
- Notebook tabs (General, Network, Advanced)
- Dropdown/Combobox
- Checkboxes
- Radio buttons
- Listbox with selection
- Slider
- Status bar
- Toolbar with large, clearly-labeled buttons
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import tkinter as tk
from tkinter import ttk

TITLE = "BackendOS Complex UI Test"


def _write_ready_file(path: str | None) -> None:
    if not path:
        return
    try:
        Path(path).write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ready-file")
    parser.add_argument("--geometry", default="860x640+80+80")
    args = parser.parse_args()

    root = tk.Tk()
    root.title(TITLE)
    root.geometry(args.geometry)
    root.minsize(700, 520)
    root.attributes("-topmost", True)

    # ---------------------------------------------------------------
    # Shared state vars
    # ---------------------------------------------------------------
    status_var = tk.StringVar(value="Ready")
    username_var = tk.StringVar(value="")
    theme_var = tk.StringVar(value="Light")
    lang_var = tk.StringVar(value="English")
    notify_var = tk.BooleanVar(value=True)
    autosave_var = tk.BooleanVar(value=False)
    network_proto_var = tk.StringVar(value="HTTP")
    proxy_var = tk.StringVar(value="")
    timeout_var = tk.IntVar(value=30)
    log_level_var = tk.StringVar(value="INFO")
    selected_plugin_var = tk.StringVar(value="")

    def _log(msg: str) -> None:
        status_var.set(msg)

    # ---------------------------------------------------------------
    # Toolbar — large buttons so UIA + OCR both detect them reliably
    # ---------------------------------------------------------------
    toolbar = tk.Frame(root, bd=2, relief="raised", bg="#e0e4ea")
    toolbar.pack(side="top", fill="x")

    btn_kwargs = {"font": ("Segoe UI", 13, "bold"), "bd": 2, "relief": "raised",
                  "padx": 16, "pady": 6, "bg": "#4a7ded", "fg": "white",
                  "activebackground": "#3a6ddd", "activeforeground": "white"}

    def toolbar_new() -> None:
        _log("New document created")

    def toolbar_save() -> None:
        _log("Settings saved")

    def toolbar_reload() -> None:
        _log("Configuration reloaded")

    tk.Button(toolbar, text="New", command=toolbar_new, **btn_kwargs).pack(side="left", padx=4, pady=4)
    tk.Button(toolbar, text="Save", command=toolbar_save, **btn_kwargs).pack(side="left", padx=4, pady=4)
    tk.Button(toolbar, text="Reload", command=toolbar_reload, **btn_kwargs).pack(side="left", padx=4, pady=4)

    # ---------------------------------------------------------------
    # Notebook (tabs)
    # ---------------------------------------------------------------
    style = ttk.Style()
    style.configure("TNotebook.Tab", font=("Segoe UI", 13), padding=[12, 6])
    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True, padx=8, pady=4)

    # === Tab 1: General ===
    tab_general = tk.Frame(notebook, bg="#f7f8fa", padx=16, pady=12)
    notebook.add(tab_general, text="General")

    tk.Label(tab_general, text="Username", font=("Segoe UI", 13), bg="#f7f8fa").grid(row=0, column=0, sticky="w", pady=8)
    username_entry = tk.Entry(tab_general, textvariable=username_var, width=32, font=("Segoe UI", 13), bd=2, relief="solid")
    username_entry.grid(row=0, column=1, sticky="ew", padx=(10, 0), pady=8)

    tk.Label(tab_general, text="Theme", font=("Segoe UI", 13), bg="#f7f8fa").grid(row=1, column=0, sticky="w", pady=8)
    theme_combo = ttk.Combobox(tab_general, textvariable=theme_var,
                               values=["Light", "Dark", "System", "High Contrast"],
                               width=22, font=("Segoe UI", 13))
    theme_combo.grid(row=1, column=1, sticky="ew", padx=(10, 0), pady=8)

    tk.Label(tab_general, text="Language", font=("Segoe UI", 13), bg="#f7f8fa").grid(row=2, column=0, sticky="w", pady=8)
    lang_combo = ttk.Combobox(tab_general, textvariable=lang_var,
                              values=["English", "Vietnamese", "Japanese", "French"],
                              width=22, font=("Segoe UI", 13))
    lang_combo.grid(row=2, column=1, sticky="ew", padx=(10, 0), pady=8)

    checks_frame = tk.Frame(tab_general, bg="#f7f8fa")
    checks_frame.grid(row=3, column=0, columnspan=2, sticky="w", pady=10)
    tk.Checkbutton(checks_frame, text="Enable notifications", variable=notify_var,
                   font=("Segoe UI", 13), bg="#f7f8fa").pack(side="left", padx=(0, 24))
    tk.Checkbutton(checks_frame, text="Auto-save", variable=autosave_var,
                   font=("Segoe UI", 13), bg="#f7f8fa").pack(side="left")

    def apply_general() -> None:
        uname = username_var.get() or "(empty)"
        _log(f"Applied: user={uname}, theme={theme_var.get()}, lang={lang_var.get()}")

    def reset_general() -> None:
        username_var.set("")
        theme_var.set("Light")
        lang_var.set("English")
        notify_var.set(True)
        autosave_var.set(False)
        _log("General settings reset")

    btns_gen = tk.Frame(tab_general, bg="#f7f8fa")
    btns_gen.grid(row=4, column=0, columnspan=2, pady=18, sticky="w")
    tk.Button(btns_gen, text="Apply", command=apply_general,
              font=("Segoe UI", 13), width=10, bd=2, relief="raised").pack(side="left", padx=(0, 10))
    tk.Button(btns_gen, text="Reset", command=reset_general,
              font=("Segoe UI", 13), width=10, bd=2, relief="raised").pack(side="left")

    for col in range(2):
        tab_general.columnconfigure(col, weight=1 if col == 1 else 0)

    # === Tab 2: Network ===
    tab_network = tk.Frame(notebook, bg="#f7f8fa", padx=16, pady=12)
    notebook.add(tab_network, text="Network")

    tk.Label(tab_network, text="Protocol", font=("Segoe UI", 13), bg="#f7f8fa").grid(row=0, column=0, sticky="w", pady=8)
    proto_frame = tk.Frame(tab_network, bg="#f7f8fa")
    proto_frame.grid(row=0, column=1, columnspan=3, sticky="w", padx=(10, 0))
    for proto in ["HTTP", "HTTPS", "SOCKS5"]:
        tk.Radiobutton(proto_frame, text=proto, variable=network_proto_var, value=proto,
                       font=("Segoe UI", 13), bg="#f7f8fa").pack(side="left", padx=6)

    tk.Label(tab_network, text="Proxy Host", font=("Segoe UI", 13), bg="#f7f8fa").grid(row=1, column=0, sticky="w", pady=8)
    proxy_entry = tk.Entry(tab_network, textvariable=proxy_var, width=32, font=("Segoe UI", 13), bd=2, relief="solid")
    proxy_entry.grid(row=1, column=1, columnspan=3, sticky="ew", padx=(10, 0), pady=8)

    tk.Label(tab_network, text="Timeout (s)", font=("Segoe UI", 13), bg="#f7f8fa").grid(row=2, column=0, sticky="w", pady=8)
    timeout_scale = tk.Scale(tab_network, variable=timeout_var, from_=5, to=120,
                             orient="horizontal", font=("Segoe UI", 11), bg="#f7f8fa", length=240)
    timeout_scale.grid(row=2, column=1, columnspan=3, sticky="ew", padx=(10, 0), pady=8)

    def test_connection() -> None:
        _log(f"Testing {network_proto_var.get()} connection... OK (timeout={timeout_var.get()}s)")

    def save_network() -> None:
        _log(f"Network saved: {network_proto_var.get()}, proxy={proxy_var.get() or 'none'}")

    btns_net = tk.Frame(tab_network, bg="#f7f8fa")
    btns_net.grid(row=3, column=0, columnspan=4, pady=18, sticky="w")
    tk.Button(btns_net, text="Test Connection", command=test_connection,
              font=("Segoe UI", 13), width=16, bd=2, relief="raised").pack(side="left", padx=(0, 10))
    tk.Button(btns_net, text="Save Network", command=save_network,
              font=("Segoe UI", 13), width=14, bd=2, relief="raised").pack(side="left")

    for col in range(4):
        tab_network.columnconfigure(col, weight=1 if col > 0 else 0)

    # === Tab 3: Advanced ===
    tab_advanced = tk.Frame(notebook, bg="#f7f8fa", padx=16, pady=12)
    notebook.add(tab_advanced, text="Advanced")

    tk.Label(tab_advanced, text="Log Level", font=("Segoe UI", 13), bg="#f7f8fa").grid(row=0, column=0, sticky="w", pady=8)
    log_combo = ttk.Combobox(tab_advanced, textvariable=log_level_var,
                              values=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
                              width=20, font=("Segoe UI", 13))
    log_combo.grid(row=0, column=1, sticky="ew", padx=(10, 0), pady=8)

    tk.Label(tab_advanced, text="Plugins", font=("Segoe UI", 13), bg="#f7f8fa").grid(row=1, column=0, sticky="nw", pady=8)
    plugin_frame = tk.Frame(tab_advanced, bg="#f7f8fa")
    plugin_frame.grid(row=1, column=1, sticky="ew", padx=(10, 0), pady=8)
    plugin_list = tk.Listbox(plugin_frame, height=5, font=("Segoe UI", 12),
                              selectmode="single", exportselection=False)
    for p in ["AutoFill", "DarkReader", "Translate", "AdBlock", "DevTools"]:
        plugin_list.insert("end", p)
    plugin_list.pack(side="left", fill="both", expand=True)
    plugin_scrollbar = tk.Scrollbar(plugin_frame, command=plugin_list.yview)
    plugin_scrollbar.pack(side="right", fill="y")
    plugin_list.config(yscrollcommand=plugin_scrollbar.set)

    def enable_plugin() -> None:
        sel = plugin_list.curselection()
        if sel:
            name = plugin_list.get(sel[0])
            selected_plugin_var.set(name)
            _log(f"Plugin enabled: {name}")
        else:
            _log("No plugin selected")

    def clear_cache() -> None:
        _log("Cache cleared successfully")

    def factory_reset() -> None:
        _log("Factory reset initiated")

    btns_adv = tk.Frame(tab_advanced, bg="#f7f8fa")
    btns_adv.grid(row=2, column=0, columnspan=2, pady=18, sticky="w")
    tk.Button(btns_adv, text="Enable Plugin", command=enable_plugin,
              font=("Segoe UI", 13), width=14, bd=2, relief="raised").pack(side="left", padx=(0, 10))
    tk.Button(btns_adv, text="Clear Cache", command=clear_cache,
              font=("Segoe UI", 13), width=14, bd=2, relief="raised").pack(side="left", padx=(0, 10))
    tk.Button(btns_adv, text="Factory Reset", command=factory_reset,
              font=("Segoe UI", 13), width=14, bd=2, relief="raised", fg="red").pack(side="left")

    for col in range(2):
        tab_advanced.columnconfigure(col, weight=1 if col == 1 else 0)

    # ---------------------------------------------------------------
    # Status bar
    # ---------------------------------------------------------------
    status_bar = tk.Frame(root, bd=2, relief="sunken", bg="#dde0e8")
    status_bar.pack(side="bottom", fill="x")
    tk.Label(status_bar, textvariable=status_var, font=("Segoe UI", 12),
             bg="#dde0e8", anchor="w").pack(side="left", padx=10, pady=4)

    root.after(250, lambda: (
        notebook.select(0),  # Always start on General tab
        username_entry.focus_set(),
        root.focus_force(),
        _write_ready_file(args.ready_file),
    ))
    root.after(1500, lambda: root.attributes("-topmost", False))
    root.mainloop()


if __name__ == "__main__":
    main()
