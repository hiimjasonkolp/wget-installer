import json
import os
import platform
import re
import shutil
import subprocess
import threading
import tkinter as tk
from tkinter import ttk, scrolledtext
from urllib.parse import urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DL_DIR = os.path.join(BASE_DIR, "downloads")
MANIFEST_PATH = os.path.join(BASE_DIR, "manifest.json")
os.makedirs(DL_DIR, exist_ok=True)
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def detect_arch() -> str:
    raw = (
        os.environ.get("PROCESSOR_ARCHW6432")
        or os.environ.get("PROCESSOR_ARCHITECTURE")
        or platform.machine()
    ).lower()
    if "arm64" in raw or "aarch64" in raw:
        return "arm64"
    if "64" in raw or "amd64" in raw or "x86_64" in raw:
        return "x64"
    return "x86"


def load_manifest() -> dict:
    if os.path.exists(MANIFEST_PATH):
        with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def run_cmd(args: list[str], timeout: int = 120) -> tuple[int, str]:
    p = subprocess.run(
        args,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
        creationflags=CREATE_NO_WINDOW,
    )
    out = ((p.stdout or "") + "\n" + (p.stderr or "")).strip()
    return p.returncode, out


def parse_winget_search(output: str) -> list[dict]:
    items = []
    header_seen = False
    for line in output.splitlines():
        s = line.rstrip()
        st = s.strip()
        if not st:
            continue
        if st.lower().startswith("name ") and " id " in st.lower():
            header_seen = True
            continue
        if st.startswith("---"):
            header_seen = True
            continue
        if not header_seen:
            continue
        if st.startswith("\\") or st.startswith("|") or st.startswith("/") or st.startswith("-"):
            continue
        parts = re.split(r"\s{2,}", st)
        if len(parts) >= 2 and "." in parts[1]:
            items.append({
                "name": parts[0].strip(),
                "id": parts[1].strip(),
                "version": parts[2].strip() if len(parts) >= 3 else "",
                "source": parts[-1].strip() if len(parts) >= 4 else "winget",
            })
    return items


def parse_winget_show(output: str) -> dict:
    info = {
        "description": "",
        "publisher": "",
        "version": "",
        "homepage": "",
        "arch_match": False,
        "raw": output.strip(),
    }
    if "No applicable installer found" not in output and output.strip():
        info["arch_match"] = True

    current_key = None
    buf = []
    key_map = {
        "publisher": "publisher",
        "version": "version",
        "description": "description",
        "homepage": "homepage",
    }

    def flush():
        if current_key and buf:
            val = " ".join(x.strip() for x in buf if x.strip()).strip()
            if val and not info[current_key]:
                info[current_key] = val

    for line in output.splitlines():
        m = re.match(r"^([A-Za-z][A-Za-z0-9 _/-]{1,28}):\s*(.*)$", line)
        if m:
            flush()
            label = m.group(1).strip().lower()
            current_key = key_map.get(label)
            buf = [m.group(2)] if current_key else []
        elif current_key and (line.startswith("  ") or line.startswith("\t")):
            buf.append(line)
        else:
            flush()
            current_key = None
            buf = []
    flush()
    return info


class SearchWgetInstallerApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.arch = detect_arch()
        self.root.title(f"WgetInstaller ({self.arch})")
        self.root.geometry("780x360")
        self.manifest = load_manifest()

        self.entry = tk.Entry(root, font=("Segoe UI", 12))
        self.entry.pack(fill="x", padx=14, pady=(14, 8))
        self.entry.focus_set()
        self.entry.bind("<Return>", lambda _e: self.start())

        self.log = scrolledtext.ScrolledText(root, state="disabled", font=("Consolas", 9), height=13)
        self.log.pack(fill="both", expand=True, padx=14, pady=(0, 14))

    def write_log(self, text: str):
        self.root.after(0, self._write_log_ui, text)

    def _write_log_ui(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def start(self):
        q = self.entry.get().strip()
        if not q:
            return
        self.entry.configure(state="disabled")
        threading.Thread(target=self._worker, args=(q,), daemon=True).start()

    def _download_and_install_url(self, url: str, args: str = ""):
        wget_exe = shutil.which("wget") or shutil.which("wget.exe")
        if not wget_exe:
            bundled = os.path.join(getattr(os, "_MEIPASS", BASE_DIR), "wget.exe")
            wget_exe = bundled if os.path.exists(bundled) else None
        if not wget_exe:
            self.write_log("[ERR] wget not found in PATH.")
            return
        name = os.path.basename(urlparse(url).path) or "installer.exe"
        out_path = os.path.join(DL_DIR, name)
        self.write_log(f"[WGET] {url} -> {out_path}")
        rc, out = run_cmd([wget_exe, "-q", "-O", out_path, url], timeout=300)
        if rc != 0 or not os.path.exists(out_path):
            self.write_log(f"[ERR] wget failed ({rc}): {out}")
            return
        if out_path.lower().endswith(".apk"):
            inst_cmd = ["adb", "-s", "emulator-5554", "install", "-r", "-d", out_path]
        elif out_path.lower().endswith(".msi"):
            inst_cmd = ["msiexec.exe", "/i", out_path] + (args.split() if args else ["/qn"])
        else:
            inst_cmd = [out_path] + (args.split() if args else [])
        self.write_log(f"[RUN] {' '.join(inst_cmd)}")
        rc, out = run_cmd(inst_cmd, timeout=300)
        self.write_log(f"[EXIT] {rc}")
        if out:
            self.write_log(out)

    def _prompt_install_popup(self, query: str, candidates: list[dict], details_map: dict[str, dict]) -> dict | None:
        result = {"selected": None}
        done = threading.Event()

        def open_dialog():
            dlg = tk.Toplevel(self.root)
            dlg.title(f"Search Results: {query}")
            dlg.geometry("720x500")
            dlg.transient(self.root)
            dlg.grab_set()

            tk.Label(
                dlg,
                text=f"Select a package ({self.arch} matching):",
                font=("Segoe UI", 10, "bold"),
            ).pack(anchor="w", padx=12, pady=(10, 4))

            tree = ttk.Treeview(dlg, columns=("name", "id", "version", "arch"), show="headings", height=6)
            tree.heading("name", text="Name")
            tree.heading("id", text="Package ID")
            tree.heading("version", text="Version")
            tree.heading("arch", text=f"{self.arch} Match")
            tree.column("name", width=220)
            tree.column("id", width=250)
            tree.column("version", width=95)
            tree.column("arch", width=95, anchor="center")
            tree.pack(fill="x", padx=12)

            for idx, item in enumerate(candidates):
                info = details_map.get(item["id"], {})
                badge = "YES" if info.get("arch_match") else "FALLBACK"
                tree.insert("", "end", iid=str(idx), values=(item["name"], item["id"], item["version"], badge))

            meta_lbl = tk.Label(dlg, text="", font=("Segoe UI", 9), fg="#333333", justify="left")
            meta_lbl.pack(anchor="w", padx=12, pady=(8, 2))

            desc_box = scrolledtext.ScrolledText(dlg, height=8, font=("Segoe UI", 9), wrap="word", state="disabled")
            desc_box.pack(fill="both", expand=True, padx=12, pady=(0, 8))

            def on_select(_evt=None):
                sel = tree.selection()
                if not sel:
                    return
                item = candidates[int(sel[0])]
                info = details_map.get(item["id"], {})
                pub = info.get("publisher") or "Unknown"
                ver = info.get("version") or item.get("version") or "Unknown"
                hp = info.get("homepage") or ""
                meta_lbl.config(text=f"ID: {item['id']}  |  Publisher: {pub}  |  Version: {ver}" + (f"  |  {hp}" if hp else ""))
                desc = info.get("description") or "No description provided by winget for this package."
                desc_box.configure(state="normal")
                desc_box.delete("1.0", "end")
                desc_box.insert("end", desc)
                desc_box.configure(state="disabled")

            tree.bind("<<TreeviewSelect>>", on_select)
            tree.selection_set("0")
            on_select()

            q_frame = tk.Frame(dlg)
            q_frame.pack(fill="x", padx=12, pady=(0, 8))
            tk.Label(
                q_frame,
                text="Would you like to install the selected package? (type y/n or click Install)",
                font=("Segoe UI", 10, "bold"),
            ).pack(anchor="w")

            confirm_entry = tk.Entry(q_frame, font=("Segoe UI", 10), width=12)
            confirm_entry.pack(anchor="w", pady=(4, 0))
            confirm_entry.focus_set()

            def finish(accept: bool):
                sel = tree.selection()
                if accept and sel:
                    result["selected"] = candidates[int(sel[0])]
                dlg.destroy()
                done.set()

            def on_confirm_enter(_evt=None):
                val = confirm_entry.get().strip().lower()
                if val in ("y", "yes", "1", "true"):
                    finish(True)
                elif val in ("n", "no", "0", "cancel"):
                    finish(False)

            confirm_entry.bind("<Return>", on_confirm_enter)
            dlg.protocol("WM_DELETE_WINDOW", lambda: finish(False))

            btns = tk.Frame(dlg)
            btns.pack(fill="x", padx=12, pady=(0, 12))
            tk.Button(btns, text="Cancel", command=lambda: finish(False)).pack(side="right", padx=(6, 0))
            tk.Button(btns, text="Install Selected", command=lambda: finish(True)).pack(side="right")

        self.root.after(0, open_dialog)
        done.wait()
        return result["selected"]

    def _worker(self, query: str):
        try:
            if urlparse(query).scheme in ("http", "https"):
                self._download_and_install_url(query)
                return

            entry = self.manifest.get(query.lower())
            if entry:
                if isinstance(entry, dict) and "urls" in entry:
                    url = entry["urls"].get(self.arch) or entry["urls"].get("x64") or ""
                    args = entry.get("args", "")
                elif isinstance(entry, dict):
                    url, args = entry.get("url", ""), entry.get("args", "")
                else:
                    url, args = str(entry), ""
                if url:
                    self._download_and_install_url(url, args)
                    return

            winget_exe = shutil.which("winget") or shutil.which("winget.exe")
            if not winget_exe:
                self.write_log("[ERR] winget not found in PATH for package search.")
                return

            self.write_log(f"[SEARCH] '{query}' (arch={self.arch})")
            rc, out = run_cmd([winget_exe, "search", "--query", query, "--accept-source-agreements"], timeout=90)
            candidates = parse_winget_search(out)[:8]
            if not candidates:
                self.write_log(f"[MISS] No winget packages matched '{query}'.")
                return

            for c in candidates:
                self.write_log(f"  - {c['name']} ({c['id']}) {c['version']}")

            details_map = {}
            for c in candidates[:6]:
                show_rc, show_out = run_cmd(
                    [winget_exe, "show", "--id", c["id"], "--exact", "-a", self.arch, "--accept-source-agreements"],
                    timeout=60,
                )
                details_map[c["id"]] = parse_winget_show(show_out if show_rc == 0 else "")

            chosen = self._prompt_install_popup(query, candidates, details_map)
            if not chosen:
                self.write_log("[CANCEL] Installation skipped.")
                return

            chosen_id = chosen["id"]
            use_arch = details_map.get(chosen_id, {}).get("arch_match", False)
            install_cmd = [winget_exe, "install", "--id", chosen_id, "--exact"]
            if use_arch:
                install_cmd += ["-a", self.arch]
            install_cmd += ["--accept-source-agreements", "--accept-package-agreements"]

            self.write_log(f"[INSTALL] {' '.join(install_cmd)}")
            rc, out = run_cmd(install_cmd, timeout=300)
            self.write_log(f"[EXIT] {rc}")
            if out:
                self.write_log(out[-1200:])
        finally:
            self.root.after(0, lambda: self.entry.configure(state="normal"))
            self.root.after(0, self.entry.focus_set)


if __name__ == "__main__":
    root = tk.Tk()
    SearchWgetInstallerApp(root)
    root.mainloop()