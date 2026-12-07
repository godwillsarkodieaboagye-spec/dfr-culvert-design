"""Desktop launcher for DFR Culvert Design.

Double-click the desktop icon (or run ``pythonw launcher.py``):
  1. starts the app's local server on a free port (only this computer can reach it),
  2. opens it in its own window (Microsoft Edge or Chrome "app mode": no tabs or address
     bar), showing a "starting…" page until the server is ready,
  3. stops the server when that window is closed.
If the app is already running, a new window is opened on it instead of a second copy.

Other options:
  --make-shortcut   create the Desktop and Start-menu icons (Windows)
  --selftest        start the server, check it answers, stop it (used by the installer build)
  --browser         open in the normal web browser instead of an app window
  --stop            stop a running copy of the app
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import webbrowser
from pathlib import Path

APP_NAME = "DFR Culvert Design"
ROOT = Path(__file__).resolve().parent
APP_SCRIPT = ROOT / "app" / "streamlit_app.py"
VERSION = (ROOT / "VERSION").read_text().strip() if (ROOT / "VERSION").exists() else "dev"
ICON = ROOT / "app" / "assets" / "dfr_culvert.ico"


def state_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(Path.home(), ".local", "share")
    p = Path(base) / APP_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def python_console() -> str:
    """python.exe (not pythonw.exe) for the server, so streamlit has normal std streams."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        cand = exe.with_name("python.exe")
        if cand.exists():
            return str(cand)
    return str(exe)


def free_port(preferred: int = 8501) -> int:
    for port in [preferred, *range(8502, 8600)]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def healthy(port: int, timeout: float = 1.5) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/_stcore/health", timeout=timeout) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


def start_server(port: int, log_path: Path) -> subprocess.Popen:
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    log = open(log_path, "w", encoding="utf-8", errors="replace")
    flags = 0
    if os.name == "nt":
        flags = subprocess.CREATE_NO_WINDOW
    return subprocess.Popen(
        [python_console(), "-m", "streamlit", "run", str(APP_SCRIPT),
         "--server.port", str(port), "--server.address", "127.0.0.1", "--server.headless", "true",
         "--browser.gatherUsageStats", "false", "--global.developmentMode", "false",
         "--server.enableStaticServing", "true"],
        cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT, env=env, creationflags=flags)


def wait_healthy(port: int, proc: subprocess.Popen | None, seconds: float = 120) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if healthy(port):
            return True
        if proc is not None and proc.poll() is not None:
            return False
        time.sleep(0.5)
    return False


LOADING_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>{name}</title>
<style>body{{font-family:Segoe UI,Arial,sans-serif;display:flex;align-items:center;justify-content:center;
height:100vh;margin:0;background:#f8fafc;color:#0f172a}}.b{{text-align:center}}
.s{{width:42px;height:42px;border:4px solid #cbd5e1;border-top-color:#1d4ed8;border-radius:50%;
animation:r 1s linear infinite;margin:0 auto 18px}}@keyframes r{{to{{transform:rotate(360deg)}}}}
small{{color:#64748b}}</style></head><body><div class="b"><div class="s"></div>
<h2>Starting {name}…</h2><small>This takes 10–30 seconds the first time.</small></div>
<script>const u="http://127.0.0.1:{port}/";
function t(){{fetch(u+"_stcore/health",{{mode:"no-cors",cache:"no-store"}}).then(()=>location.replace(u))
.catch(()=>setTimeout(t,700));}}t();</script></body></html>"""


def find_app_browser() -> str | None:
    if os.name != "nt":
        for name in ("microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
            p = shutil.which(name)
            if p:
                return p
        return None
    roots = [os.environ.get(k) for k in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA")]
    rel = [r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"]
    for r in rel:
        for root in roots:
            if root and Path(root, r).exists():
                return str(Path(root, r))
    return None


def open_window(port: int, browser_mode: bool) -> subprocess.Popen | None:
    """Open the app; returns the window's process when it can be waited on."""
    loading = state_dir() / "loading.html"
    loading.write_text(LOADING_HTML.format(name=APP_NAME, port=port), encoding="utf-8")
    exe = None if browser_mode else find_app_browser()
    if exe is None:
        webbrowser.open(f"http://127.0.0.1:{port}/")
        return None
    profile = state_dir() / "window-profile"
    return subprocess.Popen([exe, f"--app={loading.as_uri()}", f"--user-data-dir={profile}",
                             "--no-first-run", "--no-default-browser-check", "--window-size=1440,920"])


def message(text: str, title: str = APP_NAME) -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(0, text, title, 0x40)
            return
        except Exception:  # noqa: BLE001
            pass
    print(text)


def stop_pid(pid: int) -> None:
    """Stop a server process (and its children) left from an earlier run."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            os.kill(pid, 15)
    except Exception:  # noqa: BLE001
        pass


def run(browser_mode: bool = False) -> int:
    info_file = state_dir() / "server.json"
    # Already running? Open another window on it, but only if it is this version from this
    # folder. A server left from an older version (e.g. still running while the app was
    # upgraded) has had its files replaced underneath it and must be restarted.
    try:
        info = json.loads(info_file.read_text())
        same = info.get("version") == VERSION and info.get("root") == str(ROOT)
        if same and healthy(info["port"]):
            open_window(info["port"], browser_mode)
            return 0
        if info.get("pid"):
            stop_pid(int(info["pid"]))
            time.sleep(1.5)
    except Exception:  # noqa: BLE001
        pass

    port = free_port()
    log_path = state_dir() / "app.log"
    proc = start_server(port, log_path)
    info_file.write_text(json.dumps({"port": port, "pid": proc.pid, "version": VERSION, "root": str(ROOT)}))
    win = open_window(port, browser_mode)
    try:
        if not wait_healthy(port, proc):
            message(f"{APP_NAME} could not start.\n\nDetails are in:\n{log_path}")
            return 1
        if win is not None:
            win.wait()                     # window closed → stop the server
        else:
            # Normal browser: keep serving until the browser tab has gone for a while.
            while proc.poll() is None:
                time.sleep(5)
    except KeyboardInterrupt:
        pass
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
        try:
            info_file.unlink()
        except OSError:
            pass
    return 0


def page_renders() -> bool:
    try:
        from streamlit.testing.v1 import AppTest

        t0 = time.time()
        at = AppTest.from_file(str(APP_SCRIPT), default_timeout=300).run()
        labels = [r.label for r in at.radio]
        ok = not at.exception and "Catchment source" in labels
        print(f"page run in {time.time() - t0:.1f} s; exceptions: {[e.value for e in at.exception][:2]}")
        return ok
    except Exception as exc:  # noqa: BLE001
        print("page check failed:", exc)
        return False


def selftest() -> int:
    port = free_port(8650)
    log_path = Path(tempfile.gettempdir()) / "dfr_culvert_selftest.log"
    proc = start_server(port, log_path)
    try:
        ok = wait_healthy(port, proc, 180)
        if ok:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as r:
                ok = r.status == 200
        if ok:  # the map's scripts are served by the app itself (no internet needed)
            url = f"http://127.0.0.1:{port}/app/static/vendor/leaflet/leaflet.js"
            with urllib.request.urlopen(url, timeout=10) as r:
                ok = r.status == 200 and "javascript" in r.headers.get("Content-Type", "")
        if ok:  # run the whole page once, headless, and check it renders without errors
            ok = page_renders()
        print("SELFTEST", "OK" if ok else "FAILED", f"(port {port})")
        if not ok:
            print(Path(log_path).read_text(errors="replace")[-3000:])
        return 0 if ok else 1
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()


def make_shortcuts() -> int:
    if os.name != "nt":
        print("Shortcuts are created on Windows only.")
        return 0
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe") if exe.with_name("pythonw.exe").exists() else exe
    ps = f"""
$s = New-Object -ComObject WScript.Shell
$targets = @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))
foreach ($d in $targets) {{
  $l = $s.CreateShortcut((Join-Path $d '{APP_NAME}.lnk'))
  $l.TargetPath = '{pyw}'
  $l.Arguments = '"{ROOT / "launcher.py"}"'
  $l.WorkingDirectory = '{ROOT}'
  $l.IconLocation = '{ICON}'
  $l.Description = 'Culvert design for Department of Feeder Roads'
  $l.Save()
}}
"""
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr)
        return 1
    print(f"Created '{APP_NAME}' icons on the Desktop and in the Start menu.")
    return 0


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--make-shortcut" in args:
        sys.exit(make_shortcuts())
    if "--stop" in args:
        try:
            stop_pid(int(json.loads((state_dir() / "server.json").read_text())["pid"]))
            (state_dir() / "server.json").unlink()
        except Exception:  # noqa: BLE001
            pass
        sys.exit(0)
    if "--selftest" in args:
        sys.exit(selftest())
    sys.exit(run(browser_mode="--browser" in args))
