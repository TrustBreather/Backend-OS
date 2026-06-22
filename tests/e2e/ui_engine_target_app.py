from __future__ import annotations

import argparse
import os
from pathlib import Path
import tkinter as tk


TITLE = "BackendOS UI Engine E2E Target"
POPUP_TITLE = "BackendOS UI Engine E2E Popup"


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
    parser.add_argument("--geometry", default="760x520+120+120")
    args = parser.parse_args()

    root = tk.Tk()
    root.title(TITLE)
    root.geometry(args.geometry)
    root.minsize(640, 420)
    root.attributes("-topmost", True)

    status_var = tk.StringVar(value="Ready")
    email_var = tk.StringVar(value="")

    def save() -> None:
        status_var.set("Saved OK")

    def apply_email() -> None:
        status_var.set(f"Email Applied: {email_var.get()}")

    def reset() -> None:
        email_var.set("")
        status_var.set("Ready")

    def delete_account() -> None:
        status_var.set("Delete clicked")

    def open_popup() -> None:
        popup = tk.Toplevel(root)
        popup.title(POPUP_TITLE)
        popup.geometry("360x180+220+220")
        popup.attributes("-topmost", True)
        tk.Label(popup, text="Popup Blocking Save", font=("Segoe UI", 14)).pack(pady=(28, 12))
        tk.Button(popup, text="Close", command=popup.destroy, font=("Segoe UI", 12)).pack(ipadx=16, ipady=4)
        popup.focus_force()

    frame = tk.Frame(root, padx=24, pady=24, bg="#f7f8fa")
    frame.pack(fill="both", expand=True)

    tk.Label(frame, text="BackendOS Real E2E Target", font=("Segoe UI", 20, "bold"), bg="#f7f8fa").grid(
        row=0, column=0, columnspan=4, sticky="w", pady=(0, 18)
    )
    tk.Label(frame, text="Email", font=("Segoe UI", 14), bg="#f7f8fa").grid(row=1, column=0, sticky="w", pady=8)
    email_entry = tk.Entry(frame, textvariable=email_var, width=42, font=("Segoe UI", 14), bd=2, relief="solid")
    email_entry.grid(row=1, column=1, columnspan=3, sticky="ew", padx=(12, 0), pady=8)

    button_kwargs = {"font": ("Segoe UI", 14), "height": 2, "bd": 2, "relief": "raised"}
    tk.Button(frame, text="SAVE", command=save, **button_kwargs).grid(row=2, column=0, sticky="ew", pady=12)
    tk.Button(frame, text="Apply Email", command=apply_email, **button_kwargs).grid(row=2, column=1, sticky="ew", padx=12, pady=12)
    tk.Button(frame, text="Open Popup", command=open_popup, **button_kwargs).grid(row=2, column=2, sticky="ew", pady=12)
    tk.Button(frame, text="Reset", command=reset, **button_kwargs).grid(row=2, column=3, sticky="ew", padx=(12, 0), pady=12)

    tk.Frame(frame, height=2, bg="#d0d7de").grid(row=3, column=0, columnspan=4, sticky="ew", pady=18)
    tk.Button(frame, text="Delete Account", command=delete_account, font=("Segoe UI", 14), height=2, bd=2, relief="raised").grid(row=4, column=0, sticky="ew")
    tk.Label(frame, textvariable=status_var, font=("Segoe UI", 18), fg="#1a7f37", bg="#f7f8fa").grid(
        row=5, column=0, columnspan=4, sticky="w", pady=(28, 0)
    )

    for col in range(4):
        frame.columnconfigure(col, weight=1)

    root.after(250, lambda: (email_entry.focus_set(), root.focus_force(), _write_ready_file(args.ready_file)))
    root.after(1500, lambda: root.attributes("-topmost", False))
    root.mainloop()


if __name__ == "__main__":
    main()
