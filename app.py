"""Desktop window for the crawler. Run: python app.py"""
import csv
import math
import queue
import threading
from tkinter import filedialog, messagebox, ttk
from tkinter import font as tkfont

import customtkinter as ctk

from crawler import COLUMNS, DELIMITER, NOT_CHECKED, crawl, normalise_input

WIDE = {"source_page", "link_text", "link_url", "final_url", "error", "slowest_element", "js_errors"}
THEMES = {
    "Dark": {"bg": "#242424", "fg": "#e6e6e6", "head": "#333333", "select": "#1f538d", "bad": "#ff8a80"},
    "Light": {"bg": "#ffffff", "fg": "#1a1a1a", "head": "#e4e4e4", "select": "#1f6aa5", "bad": "#b3261e"},
}
MAX_DELAY = 3600


def parse_delay(low_text, high_text):
    """Turn the two delay fields into (min, max) seconds; ValueError explains bad input."""
    try:
        low, high = (float(text.strip().replace(",", ".")) for text in (low_text, high_text))
    except ValueError:
        raise ValueError("The wait between pages must be two numbers, for example 1 and 3.") from None
    if not (math.isfinite(low) and math.isfinite(high)) or low < 0 or max(low, high) > MAX_DELAY:
        raise ValueError(f"The wait between pages must be from 0 to {MAX_DELAY} seconds.")
    if low > high:
        raise ValueError('In the wait between pages, "from" cannot be larger than "to".')
    return low, high


def parse_limit(text):
    """Page limit as a number, or None if the field is empty."""
    text = text.strip()
    if not text:
        return None
    if not text.isdecimal() or int(text) == 0:
        raise ValueError("The page limit must be a whole number above 0, or empty for no limit.")
    return int(text)


def read_csv(path):
    with open(path, newline="", encoding="utf-8-sig") as file:
        rows = list(csv.reader(file, delimiter=DELIMITER))
    if not rows or rows[0] != COLUMNS or any(len(row) != len(COLUMNS) for row in rows):
        raise ValueError("This file was not exported by this app.")
    return rows[1:]


def is_problem(row):
    status, error = row[COLUMNS.index("status_code")], row[COLUMNS.index("error")]
    return (error not in ("", NOT_CHECKED)) or (status.isdigit() and int(status) >= 400)


def sort_key(value):
    """Numbers by size, then text, then empty cells."""
    try:
        return 0, float(value), ""
    except ValueError:
        return (1 if value else 2), 0, value.lower()


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title("Simple Website Crawler")
        self.geometry("1150x700")
        self.minsize(760, 480)
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.worker = None
        self.closing = False
        self.rows = []
        self.sorted_by = (None, False)

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(5, weight=1)
        self._build_controls()
        self._build_table()
        self.apply_theme("Dark")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.after(100, self.poll)

    def _build_controls(self):
        top = ctk.CTkFrame(self, fg_color="transparent")
        top.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 6))
        top.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(top, text="Website address").grid(row=0, column=0, padx=(0, 10))
        self.url = ctk.CTkEntry(top, placeholder_text="https://example.com/blog/")
        self.url.grid(row=0, column=1, sticky="ew")
        self.url.bind("<Return>", lambda event: self.start())
        self.theme = ctk.CTkSwitch(
            top, text="Dark mode",
            command=lambda: self.apply_theme("Dark" if self.theme.get() else "Light"),
        )
        self.theme.select()
        self.theme.grid(row=0, column=2, padx=(16, 0))

        options = ctk.CTkFrame(self, fg_color="transparent")
        options.grid(row=1, column=0, sticky="w", padx=16, pady=6)
        self.whole_host = ctk.BooleanVar(value=False)
        ctk.CTkRadioButton(options, text="Only this domain and location",
                           variable=self.whole_host, value=False).pack(side="left")
        ctk.CTkRadioButton(options, text="Every <a> link (external links checked once)",
                           variable=self.whole_host, value=True).pack(side="left", padx=20)

        pace = ctk.CTkFrame(self, fg_color="transparent")
        pace.grid(row=2, column=0, sticky="w", padx=16, pady=6)
        ctk.CTkLabel(pace, text="Wait between pages: from").pack(side="left")
        self.delay_min = ctk.CTkEntry(pace, width=56)
        self.delay_min.insert(0, "1")
        self.delay_min.pack(side="left", padx=6)
        ctk.CTkLabel(pace, text="to").pack(side="left")
        self.delay_max = ctk.CTkEntry(pace, width=56)
        self.delay_max.insert(0, "3")
        self.delay_max.pack(side="left", padx=6)
        ctk.CTkLabel(pace, text="seconds (random)").pack(side="left", padx=(0, 24))
        ctk.CTkLabel(pace, text="Page limit").pack(side="left")
        self.limit = ctk.CTkEntry(pace, width=70, placeholder_text="none")
        self.limit.pack(side="left", padx=(6, 24))
        ctk.CTkLabel(pace, text="Pages at once").pack(side="left")
        self.parallel = ctk.CTkOptionMenu(pace, width=64, values=[str(n) for n in range(1, 9)])
        self.parallel.pack(side="left", padx=6)

        actions = ctk.CTkFrame(self, fg_color="transparent")
        actions.grid(row=3, column=0, sticky="w", padx=16, pady=6)
        self.start_button = ctk.CTkButton(actions, text="Start", width=100, command=self.start)
        self.start_button.pack(side="left")
        self.stop_button = ctk.CTkButton(actions, text="Stop", width=100, command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=8)
        self.open_button = ctk.CTkButton(actions, text="Open CSV", width=100, command=self.open_csv)
        self.open_button.pack(side="left")

        progress = ctk.CTkFrame(self, fg_color="transparent")
        progress.grid(row=4, column=0, sticky="ew", padx=16, pady=6)
        progress.grid_columnconfigure(0, weight=1)
        self.bar = ctk.CTkProgressBar(progress)
        self.bar.set(0)
        self.bar.grid(row=0, column=0, sticky="ew")
        self.status = ctk.CTkLabel(progress, text="Enter an address and press Start.",
                                   anchor="w", justify="left", wraplength=1000)
        self.status.grid(row=1, column=0, sticky="ew", pady=(4, 0))

    def _build_table(self):
        frame = ctk.CTkFrame(self)
        frame.grid(row=5, column=0, sticky="nsew", padx=16, pady=(6, 16))
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)
        self.table = ttk.Treeview(frame, columns=COLUMNS, show="headings")
        for column in COLUMNS:
            self.table.heading(column, text=column, command=lambda c=column: self.sort(c))
            self.table.column(column, width=240 if column in WIDE else 130, stretch=False)
        vertical = ctk.CTkScrollbar(frame, command=self.table.yview)
        horizontal = ctk.CTkScrollbar(frame, orientation="horizontal", command=self.table.xview)
        self.table.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        self.table.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")

    def apply_theme(self, name):
        ctk.set_appearance_mode(name)
        colors = THEMES[name]
        style = ttk.Style(self)
        style.theme_use("clam")  # the native Windows theme ignores heading colours
        row_height = tkfont.nametofont("TkDefaultFont").metrics("linespace") + 10
        style.configure("Treeview", background=colors["bg"], fieldbackground=colors["bg"],
                        foreground=colors["fg"], rowheight=row_height, borderwidth=0,
                        bordercolor=colors["head"], lightcolor=colors["head"], darkcolor=colors["head"])
        style.configure("Treeview.Heading", background=colors["head"], foreground=colors["fg"], relief="flat")
        style.map("Treeview", background=[("selected", colors["select"])], foreground=[("selected", "#ffffff")])
        style.map("Treeview.Heading", background=[("active", colors["select"])],
                  foreground=[("active", "#ffffff")])
        self.table.tag_configure("bad", foreground=colors["bad"])

    def start(self):
        if self.worker:
            return
        try:
            normalise_input(self.url.get())
        except ValueError:
            messagebox.showerror("Check the address", "Enter a website address, for example https://example.com/blog/")
            return
        try:
            delay = parse_delay(self.delay_min.get(), self.delay_max.get())
        except ValueError as error:
            messagebox.showerror("Check the wait time", str(error))
            return
        try:
            limit = parse_limit(self.limit.get())
        except ValueError as error:
            messagebox.showerror("Check the page limit", str(error))
            return
        path = filedialog.asksaveasfilename(
            title="Save results as", defaultextension=".csv", initialfile="crawl.csv",
            filetypes=[("CSV file", "*.csv")],
        )
        if not path:
            return
        self.stop_event.clear()
        self.set_running(True)
        self.bar.set(0)
        self.status.configure(text="Starting Chrome...")
        self.worker = threading.Thread(
            target=self.run_crawl, args=(self.url.get(), self.whole_host.get(), delay, path, limit, int(self.parallel.get())))
        self.worker.start()

    def run_crawl(self, url, whole_host, delay, path, limit, parallel):
        """Worker thread: talks to the window only through the queue."""
        try:
            message = crawl(url, whole_host, delay, path, self.stop_event,
                            lambda *progress: self.events.put(("progress", progress)),
                            limit, parallel)
            self.events.put(("done", (path, message)))
        except Exception as error:
            self.events.put(("failed", str(error)))

    def poll(self):
        while not self.events.empty():
            kind, data = self.events.get()
            if kind == "progress":
                done, queued, url = data
                self.bar.set(done / (done + queued + 1))
                if not self.stop_event.is_set():
                    self.status.configure(text=f"{done} done, {queued} queued. Now: {url}")
                continue
            self.worker = None
            if self.closing:
                self.destroy()
                return
            self.set_running(False)
            if kind == "done":
                path, message = data
                self.bar.set(1)
                if self.show_csv(path):
                    self.status.configure(text=f"{message} {len(self.rows)} rows in {path}")
            else:
                self.status.configure(text="The crawl failed.")
                messagebox.showerror("The crawl failed", data)
        self.after(100, self.poll)

    def set_running(self, running):
        self.start_button.configure(state="disabled" if running else "normal")
        self.open_button.configure(state="disabled" if running else "normal")
        self.stop_button.configure(state="normal" if running else "disabled")

    def stop(self):
        self.stop_event.set()
        self.stop_button.configure(state="disabled")
        self.status.configure(text="Stopping after the pages now loading...")

    def close(self):
        if not self.worker:
            self.destroy()
            return
        self.closing = True  # poll() closes the window once the CSV is saved
        self.stop()

    def open_csv(self):
        path = filedialog.askopenfilename(title="Open results", filetypes=[("CSV file", "*.csv")])
        if path and self.show_csv(path):
            self.status.configure(text=f"{len(self.rows)} rows in {path}")

    def show_csv(self, path):
        try:
            self.rows = read_csv(path)
        except (OSError, ValueError, csv.Error) as error:
            messagebox.showerror("Cannot open the file", str(error))
            return False
        self.sorted_by = (None, False)
        self.fill_table()
        return True

    def sort(self, column):
        reverse = self.sorted_by == (column, False)
        self.sorted_by = (column, reverse)
        index = COLUMNS.index(column)
        self.rows.sort(key=lambda row: sort_key(row[index]), reverse=reverse)
        self.fill_table()

    def fill_table(self):
        column, reverse = self.sorted_by
        for name in COLUMNS:
            arrow = (" ▼" if reverse else " ▲") if name == column else ""
            self.table.heading(name, text=name + arrow)
        self.table.delete(*self.table.get_children())
        for row in self.rows:
            self.table.insert("", "end", values=row, tags=("bad",) if is_problem(row) else ())


if __name__ == "__main__":
    App().mainloop()
