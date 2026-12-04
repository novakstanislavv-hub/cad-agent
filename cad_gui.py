"""Local CAD Agent control window. Explicit execution, no network exchange."""
import os
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from job_runner import execute, import_job, parse_job

VERSION = "0.2.0"


class ControlCenter:
    def __init__(self, root):
        self.root = root
        self.job = None
        self.result = None
        self.summary = ""
        self.busy = False
        self.events = Queue()
        root.title(f"CAD Agent — Центр управления {VERSION}")
        root.geometry("760x480")
        root.minsize(640, 420)
        root.protocol("WM_DELETE_WINDOW", self.close)
        frame = ttk.Frame(root, padding=18)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="CAD Agent", font=("TkDefaultFont", 18, "bold")).pack(anchor="w")
        ttk.Label(frame, text="Локальные задания • Без передачи в сеть").pack(anchor="w", pady=(0, 16))
        self.selected = tk.StringVar(value="Задание не выбрано")
        self.status = tk.StringVar(value="Выберите проверенное локальное задание JSON.")
        self.choose_btn = ttk.Button(frame, text="Выбрать задание JSON", command=self.choose)
        self.choose_btn.pack(anchor="w")
        self.import_btn = ttk.Button(frame, text="Получить задание из буфера обмена", command=self.import_clipboard)
        self.import_btn.pack(anchor="w", pady=(4, 0))
        ttk.Label(frame, textvariable=self.selected, wraplength=530).pack(fill="x", pady=8)
        self.run_btn = ttk.Button(frame, text="Выполнить задание", command=self.run, state="disabled")
        self.run_btn.pack(anchor="w", pady=(0, 12))
        ttk.Label(frame, textvariable=self.status, wraplength=530).pack(fill="x", pady=(0, 8))
        self.output = tk.Text(frame, height=8, wrap="word", state="disabled")
        self.output.pack(fill="both", expand=True)
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(10, 0))
        self.open_btn = ttk.Button(buttons, text="Открыть папку результата", command=self.open_folder, state="disabled")
        self.open_btn.pack(side="left", padx=(0, 8))
        self.copy_btn = ttk.Button(buttons, text="Копировать краткий отчёт", command=self.copy, state="disabled")
        self.copy_btn.pack(side="left")

    def show(self, text):
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.insert("1.0", text)
        self.output.configure(state="disabled")

    def select(self, path):
        self.job = Path(path)
        self.selected.set(str(self.job))
        self.status.set("Задание выбрано. Для запуска нажмите кнопку выполнения.")
        self.clear_result()
        self.run_btn.configure(state="normal")

    def choose(self):
        name = filedialog.askopenfilename(parent=self.root, title="Выберите локальное задание", filetypes=[("JSON", "*.json")])
        if name:
            self.select(name)

    def import_clipboard(self):
        if self.busy:
            return
        initial = self.job.parent if self.job is not None else Path.home()
        self.job = None
        self.selected.set("Задание не выбрано")
        self.run_btn.configure(state="disabled")
        self.clear_result()
        try:
            text = self.root.clipboard_get()
            job = parse_job(text.encode("utf-8"))
            folder = filedialog.askdirectory(
                parent=self.root, title=f"Выберите локальную папку с {job['input']}",
                initialdir=str(initial), mustexist=True)
            if not folder:
                self.status.set("Импорт отменён. Задание не выбрано.")
                return
            path = import_job(text, folder)
            self.select(path)
            self.status.set("Задание импортировано. Проверьте данные и отдельно нажмите «Выполнить задание».")
            self.show(f"OPERATION: {job['operation']}\nINPUT: {job['input']}\nЗадание ещё не выполнялось.")
        except Exception as exc:
            self.status.set("Импорт отклонён. Задание не выбрано.")
            self.show(f"ERROR: {exc}")

    def clear_result(self):
        self.result = None
        self.summary = ""
        self.show("")
        self.open_btn.configure(state="disabled")
        self.copy_btn.configure(state="disabled")

    def run(self):
        if self.busy or self.job is None:
            return
        self.busy = True
        self.clear_result()
        self.choose_btn.configure(state="disabled")
        self.import_btn.configure(state="disabled")
        self.run_btn.configure(state="disabled")
        self.status.set("Выполняется проверка задания и чтение DXF…")
        Thread(target=self.worker, args=(self.job,), daemon=False).start()
        self.root.after(50, self.poll)

    def worker(self, job):
        try:
            path, report = execute(job)
            self.events.put((path, report, None))
        except Exception as exc:
            self.events.put((None, None, str(exc)))

    def poll(self):
        try:
            path, report, error = self.events.get_nowait()
        except Empty:
            self.root.after(50, self.poll)
            return
        self.busy = False
        self.choose_btn.configure(state="normal")
        self.import_btn.configure(state="normal")
        self.run_btn.configure(state="normal")
        if error is not None:
            self.status.set("Задание отклонено или завершилось ошибкой.")
            self.show(f"ERROR: {error}")
            return
        self.result = path
        self.summary = (
            f"OPERATION: {report['operation']}\n"
            f"OBJECTS: {report['inventory']['objects']}\n"
            f"SOURCE UNCHANGED: {report['source_unchanged']}\n"
            f"JOB UNCHANGED: {report['job_unchanged']}\n"
            f"JOB {'PASSED' if report['passed'] else 'FAILED'}"
        )
        self.status.set("Задание выполнено. Отчёт сохранён локально.")
        self.show(self.summary + f"\n\nRESULT: {path}")
        self.open_btn.configure(state="normal")
        self.copy_btn.configure(state="normal")

    def open_folder(self):
        if self.result is not None:
            try:
                if os.name != "nt":
                    raise RuntimeError("Opening the folder is supported on Windows only.")
                os.startfile(str(self.result.parent))
            except Exception as exc:
                messagebox.showerror("CAD Agent", str(exc), parent=self.root)

    def copy(self):
        if self.summary:
            self.root.clipboard_clear()
            self.root.clipboard_append(self.summary)
            self.status.set("Краткий отчёт скопирован без пути и координат. Проверьте перед передачей.")

    def close(self):
        if self.busy:
            messagebox.showinfo("CAD Agent", "Дождитесь окончания текущего задания.", parent=self.root)
        else:
            self.root.destroy()


def main():
    root = tk.Tk()
    ControlCenter(root)
    root.mainloop()


if __name__ == "__main__":
    main()
