import os
import sys
import re
import json
import time
import logging
import threading
import subprocess
import ctypes
import datetime
import tkinter as tk
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import webbrowser
import zipfile
import shutil
import uuid

import customtkinter as ctk
import pystray
import psutil
import pyperclip
from PIL import Image, ImageDraw
from tkinter import messagebox, filedialog

APP_NAME = "ZapretDesk"


def resource_path(relative_path):
    base_path = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    return base_path / relative_path


APP_ICON = resource_path("ZapretDesk_Flowseal_icon.ico")
STARTUP_TASK_NAME = "ZapretDesk"
LEGACY_STARTUP_TASK_NAME = "FlowsealManager"
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)


def decode_windows_output(data):
    """Decode redirected Windows console output using the active OEM code page."""
    if not data:
        return ""
    try:
        codepage = ctypes.windll.kernel32.GetOEMCP()
        return data.decode(f"cp{codepage}", errors="replace")
    except Exception:
        return data.decode("utf-8", errors="replace")


def run_schtasks(arguments, timeout=20):
    """Run schtasks without assuming that its console output is UTF-8."""
    return subprocess.run(
        ["schtasks.exe", *arguments], capture_output=True, text=False,
        creationflags=CREATE_NO_WINDOW, timeout=timeout
    )


def make_hidden_strategy_launcher(strategy_path):
    """Create a temporary same-folder BAT copy that starts winws2 without a taskbar window.

    Keeping the launcher beside the original preserves %~dp0 and all Flowseal
    relative paths. The original Flowseal strategy is never modified.
    """
    try:
        original = strategy_path.read_bytes()
        pattern = re.compile(
            rb'(?im)^(?P<indent>[ 	]*)start[ 	]+"zapret:[ 	]*%~n0"[ 	]+/min[ 	]+"%BIN%winws2\.exe"',
        )
        replacement = rb'\g<indent>start "" /b "%BIN%winws2.exe"'
        modified, count = pattern.subn(replacement, original, count=1)
        if count != 1:
            logging.warning(
                "No supported winws2 start line found in %s; using original BAT",
                strategy_path.name
            )
            return strategy_path

        launcher = strategy_path.with_name(
            f".ZapretDesk-{strategy_path.stem}-{uuid.uuid4().hex[:8]}.bat"
        )
        launcher.write_bytes(modified)
        try:
            ctypes.windll.kernel32.SetFileAttributesW(str(launcher), 0x2)  # FILE_ATTRIBUTE_HIDDEN
        except Exception:
            pass
        logging.info("Created hidden Flowseal launcher for %s", strategy_path.name)
        return launcher
    except Exception:
        logging.exception("Could not prepare hidden launcher for %s; using original BAT",
                          strategy_path.name)
        return strategy_path


def cleanup_hidden_launcher_after_exit(process, launcher_path):
    """Remove the temporary BAT only after cmd.exe has finished reading it."""
    if launcher_path == None:
        return
    try:
        process.wait(timeout=45)
        try:
            ctypes.windll.kernel32.SetFileAttributesW(str(launcher_path), 0x80)  # NORMAL
        except Exception:
            pass
        launcher_path.unlink(missing_ok=True)
        logging.info("Removed temporary hidden launcher: %s", launcher_path.name)
    except subprocess.TimeoutExpired:
        logging.warning("Temporary launcher left in place because its BAT process is still active: %s",
                        launcher_path.name)
    except Exception:
        logging.exception("Could not remove temporary launcher: %s", launcher_path)


if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent

# ROOT is the application folder. User data lives separately so updates and
# installations in protected folders do not overwrite settings or logs.
APP_DIR = ROOT
LOCAL_APP_DATA = Path(os.environ.get(
    "LOCALAPPDATA", str(Path.home() / "AppData" / "Local")
)).expanduser()
DATA_DIR = LOCAL_APP_DATA / APP_NAME
DATA_DIR.mkdir(parents=True, exist_ok=True)

# One-time, non-destructive migration from v0.9 data stored beside the app.
def migrate_legacy_data():
    migrated = []
    for filename in ("config.json", "stats.json", "manager.log"):
        old_path = APP_DIR / filename
        new_path = DATA_DIR / filename
        if old_path.is_file() and not new_path.exists():
            try:
                shutil.copy2(old_path, new_path)
                migrated.append(filename)
            except OSError:
                # Keep the old file intact; startup can still be diagnosed via
                # the console if the profile directory is not writable.
                pass
    return migrated

migrate_legacy_data()

FLOWSEAL_DIR = ROOT
BIN_DIR = FLOWSEAL_DIR / "bin"
LISTS_DIR = FLOWSEAL_DIR / "lists"
WINWS_EXE = BIN_DIR / "winws2.exe"
DOMAIN_LIST = LISTS_DIR / "list-general.txt"
CONFIG_FILE = DATA_DIR / "config.json"
STATS_FILE = DATA_DIR / "stats.json"
LOG_FILE = DATA_DIR / "manager.log"


def configure_flowseal_directory(path):
    """Update paths that belong to the selected Flowseal installation."""
    global FLOWSEAL_DIR, BIN_DIR, LISTS_DIR, WINWS_EXE, DOMAIN_LIST
    FLOWSEAL_DIR = Path(path).expanduser().resolve()
    BIN_DIR = FLOWSEAL_DIR / "bin"
    LISTS_DIR = FLOWSEAL_DIR / "lists"
    WINWS_EXE = BIN_DIR / "winws2.exe"
    DOMAIN_LIST = LISTS_DIR / "list-general.txt"


def validate_flowseal_directory(path):
    """Validate the expected Flowseal folder layout without changing any files."""
    folder = Path(path)
    required = [
        folder.is_dir(),
        (folder / "bin").is_dir(),
        (folder / "bin" / "winws2.exe").is_file(),
        (folder / "lists").is_dir(),
        (folder / "lists" / "list-general.txt").is_file(),
    ]
    return all(required)

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

BG = "#202124"
PANEL = "#292A2D"
PANEL_ALT = "#242629"
BORDER = "#3A3B3F"
TEXT = "#E6E6E6"
MUTED = "#96989D"
BLUE = "#55B8D5"
GREEN = "#78B995"
RED = "#D87575"
YELLOW = "#D9B66F"

logging.basicConfig(
    filename=str(LOG_FILE), level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    encoding="utf-8"
)
logging.info("========== APPLICATION START ==========")

def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        logging.exception("Administrator check failed")
        return False

def restart_as_admin():
    if os.name != "nt" or is_admin():
        return True
    try:
        if getattr(sys, "frozen", False):
            executable = sys.executable
            arguments = subprocess.list2cmdline(sys.argv[1:])
        else:
            executable = sys.executable
            arguments = subprocess.list2cmdline([str(Path(__file__).resolve())] + sys.argv[1:])
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", executable, arguments, str(ROOT), 1
        )
        if result <= 32:
            raise RuntimeError(f"UAC launch failed: {result}")
        return False
    except Exception:
        logging.exception("Administrator restart failed")
        try:
            ctypes.windll.user32.MessageBoxW(
                0, "Не удалось получить права администратора.", APP_NAME, 0x10
            )
        except Exception:
            pass
        return False

def normalize_domain(raw):
    if not raw:
        return None
    value = raw.strip().splitlines()[0].strip()
    if not value:
        return None
    if "://" not in value:
        value = "//" + value
    try:
        domain = urlsplit(value).hostname
    except Exception:
        return None
    if not domain:
        return None
    domain = domain.strip().lower().rstrip(".")
    if domain.startswith("www."):
        domain = domain[4:]
    try:
        domain = domain.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if len(domain) > 253:
        return None
    labels = domain.split(".")
    pattern = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
    if len(labels) < 2 or len(labels[-1]) < 2:
        return None
    if not all(pattern.fullmatch(label) for label in labels):
        return None
    return domain

class FlowsealApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        if APP_ICON.is_file():
            try:
                self.iconbitmap(default=str(APP_ICON))
            except Exception:
                logging.exception("Could not apply application icon")
        self.geometry("1240x790")
        self.minsize(1050, 680)
        self.configure(fg_color=BG)

        self.lock = threading.RLock()
        self.strategy_lock = threading.Lock()
        self.stopping = False
        self.closing = False
        self.tray_icon = None
        self.tray_thread = None
        self.tray_ready = False
        self.selected_strategy = None
        self.running = False
        self.session_started = None
        self.session_elapsed_before = 0
        self.last_detected_running = False
        self.current_page = "Обзор"

        # Rolling one-minute performance samples (one sample per second).
        self.performance_history = {
            "system_cpu": deque(maxlen=60),
            "system_ram": deque(maxlen=60),
            "process_cpu": deque(maxlen=60),
            "process_ram": deque(maxlen=60),
        }
        self.performance_values = {
            "system_cpu": 0.0, "system_ram": 0.0,
            "process_cpu": None, "process_ram": None,
            "pid": None,
        }
        self.performance_canvas = None
        self.performance_value_labels = {}

        self.stats = self.load_stats()
        self.strategies = []
        self.domains = []
        self.load_config()
        self.strategies = self.get_strategies()
        self.domains = self.read_domains()
        if self.selected_strategy not in self.strategies:
            self.selected_strategy = self.strategies[0] if self.strategies else None
        self.startup_enabled = self.startup_task_exists()
        self.update_check_status = "Проверка ещё не выполнялась"
        self.installed_flowseal_version = self.detect_installed_flowseal_version()
        self.latest_release = None
        self.update_status_label = None
        self.update_check_button = None

        self.build_shell()
        self.show_page("Обзор")
        self.refresh_all()
        self.protocol("WM_DELETE_WINDOW", self.hide_to_tray)
        self.after(1000, self.tick)
        self.after(1200, self.migrate_legacy_startup_task)

        # Manager may start with Windows, but Flowseal itself is always started manually.
        self.start_tray()
        # Check official stable Flowseal release shortly after the UI appears.
        self.after(2500, lambda: self.check_flowseal_updates(silent=True))

    # ---------- Windows startup ----------
    def migrate_legacy_startup_task(self):
        """Rename the legacy scheduled task without losing the startup setting."""
        if os.name != "nt":
            return
        try:
            old_task = run_schtasks(["/Query", "/TN", LEGACY_STARTUP_TASK_NAME], timeout=10)
            if old_task.returncode != 0:
                return
            new_task = run_schtasks(["/Query", "/TN", STARTUP_TASK_NAME], timeout=10)
            if new_task.returncode == 0:
                run_schtasks(["/Delete", "/TN", LEGACY_STARTUP_TASK_NAME, "/F"], timeout=20)
                self.startup_enabled = True
                return
            if self.set_startup_task(True):
                self.startup_enabled = True
                if hasattr(self, "startup_switch"):
                    self.startup_switch.select()
                    self.startup_switch.configure(text="Включено")
        except Exception:
            logging.exception("Legacy startup migration failed")

    def startup_task_exists(self):
        """Return True when the current user's logon task is registered."""
        if os.name != "nt":
            return False
        try:
            for task_name in (STARTUP_TASK_NAME, LEGACY_STARTUP_TASK_NAME):
                result = run_schtasks(["/Query", "/TN", task_name], timeout=10)
                if result.returncode == 0:
                    return True
            return False
        except Exception:
            logging.exception("Startup task query failed")
            return False

    def set_startup_task(self, enabled):
        """Create/remove an elevated logon task for the currently signed-in user."""
        if os.name != "nt":
            self.notify_user("Автозапуск доступен только в Windows.")
            return False
        try:
            if enabled:
                if getattr(sys, "frozen", False):
                    executable = sys.executable
                    app_args = []
                else:
                    executable = sys.executable
                    pythonw = Path(sys.executable).with_name("pythonw.exe")
                    if pythonw.is_file():
                        executable = str(pythonw)
                    app_args = [str(Path(__file__).resolve())]
                task_command = subprocess.list2cmdline([executable] + app_args)

                # Omit /RU and /IT: schtasks binds the task to the current
                # account without requiring a separately supplied password.
                result = run_schtasks([
                    "/Create", "/TN", STARTUP_TASK_NAME,
                    "/SC", "ONLOGON", "/TR", task_command,
                    "/RL", "HIGHEST", "/F"
                ], timeout=20)
                if result.returncode != 0:
                    detail = decode_windows_output(result.stderr or result.stdout).strip()
                    raise RuntimeError(detail or "Планировщик заданий Windows не создал задачу.")
            else:
                failures = []
                for task_name in (STARTUP_TASK_NAME, LEGACY_STARTUP_TASK_NAME):
                    query = run_schtasks(["/Query", "/TN", task_name], timeout=10)
                    if query.returncode != 0:
                        continue
                    result = run_schtasks(["/Delete", "/TN", task_name, "/F"], timeout=20)
                    if result.returncode != 0:
                        detail = decode_windows_output(result.stderr or result.stdout).strip()
                        failures.append(detail or f"Не удалось удалить задачу {task_name}")
                if failures:
                    raise RuntimeError("; ".join(failures))

            if enabled:
                legacy_query = run_schtasks(["/Query", "/TN", LEGACY_STARTUP_TASK_NAME], timeout=10)
                if legacy_query.returncode == 0:
                    legacy_delete = run_schtasks(
                        ["/Delete", "/TN", LEGACY_STARTUP_TASK_NAME, "/F"], timeout=20
                    )
                    if legacy_delete.returncode != 0:
                        logging.warning(
                            "Could not remove legacy startup task: %s",
                            decode_windows_output(legacy_delete.stderr or legacy_delete.stdout)
                        )

            logging.info("Windows startup %s", "enabled" if enabled else "disabled")
            self.add_event("Автозапуск Manager включён" if enabled else "Автозапуск Manager отключён")
            return True
        except Exception as exc:
            logging.exception("Cannot change Windows startup task")
            messagebox.showerror(
                APP_NAME,
                f"Не удалось {'включить' if enabled else 'отключить'} автозапуск.\n\n{exc}"
            )
            return False

    def toggle_startup(self):
        desired = not self.startup_enabled
        if self.set_startup_task(desired):
            self.startup_enabled = desired
            self.startup_switch.configure(text="Включено" if desired else "Выключено")
        else:
            if self.startup_enabled:
                self.startup_switch.select()
            else:
                self.startup_switch.deselect()

    # ---------- persistence ----------
    def load_stats(self):
        defaults = {
            "launches": 0, "switches": 0, "events": [],
            "total_runtime_seconds": 0, "last_session_seconds": 0
        }
        try:
            if STATS_FILE.exists():
                data = json.loads(STATS_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    defaults.update(data)
        except Exception:
            logging.exception("Statistics loading failed")
        return defaults

    def save_stats(self):
        try:
            tmp = STATS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.stats, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, STATS_FILE)
        except Exception:
            logging.exception("Statistics saving failed")

    def add_event(self, message):
        self.stats.setdefault("events", []).insert(0, {
            "time": time.strftime("%H:%M:%S"),
            "date": time.strftime("%d.%m.%Y"),
            "message": message
        })
        self.stats["events"] = self.stats["events"][:150]
        logging.info(message)
        self.save_stats()
        self.safe_ui(lambda: self.update_sidebar())

    def load_config(self):
        global FLOWSEAL_DIR
        try:
            data = {}
            if CONFIG_FILE.exists():
                data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            saved_path = data.get("flowseal_path")
            candidate = Path(saved_path).expanduser() if saved_path else APP_DIR
            if validate_flowseal_directory(candidate):
                configure_flowseal_directory(candidate)
            else:
                # Keep a legacy installation beside Manager working when possible.
                configure_flowseal_directory(APP_DIR)
                if saved_path:
                    logging.warning("Saved Flowseal path is unavailable: %s", saved_path)
            self.selected_strategy = data.get("selected_strategy")
        except Exception:
            logging.exception("Configuration loading failed")
            configure_flowseal_directory(APP_DIR)
            self.selected_strategy = None

    def save_config(self):
        try:
            tmp = CONFIG_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(
                {
                    "selected_strategy": self.selected_strategy,
                    "flowseal_path": str(FLOWSEAL_DIR),
                },
                ensure_ascii=False, indent=4
            ), encoding="utf-8")
            os.replace(tmp, CONFIG_FILE)
        except Exception:
            logging.exception("Configuration saving failed")
            self.notify_user("Ошибка сохранения настроек. Проверь журнал приложения.")

    # ---------- Flowseal release check ----------
    FLOWSEAL_RELEASE_API = "https://api.github.com/repos/Flowseal/zapret-discord-youtube/releases/latest"
    FLOWSEAL_RELEASES_URL = "https://github.com/Flowseal/zapret-discord-youtube/releases"

    def detect_installed_flowseal_version(self):
        """Read Flowseal's own LOCAL_VERSION marker from service.bat.

        Do not infer a release from executable names: custom and partially
        updated installations can contain the same binaries.
        """
        service_file = FLOWSEAL_DIR / "service.bat"
        if not service_file.is_file():
            logging.info("Flowseal local version is unknown: service.bat not found")
            return None
        try:
            content = service_file.read_text(encoding="utf-8-sig", errors="replace")
            match = re.search(
                r'^\s*set\s+"?LOCAL_VERSION\s*=\s*([^"\r\n]+)',
                content, flags=re.IGNORECASE | re.MULTILINE
            )
            if not match:
                logging.info("Flowseal local version marker not found in service.bat")
                return None
            version = match.group(1).strip().strip('"').strip()
            return version or None
        except Exception:
            logging.exception("Could not read Flowseal local version")
            return None

    @staticmethod
    def compare_flowseal_versions(local, latest):
        """Return -1, 0 or 1; prereleases sort below the matching stable version."""
        def parts(value):
            value = str(value or "").strip().lstrip("vV")
            match = re.fullmatch(
                r"(\d+(?:\.\d+)*)(?:[-.]?([a-zA-Z]+)(\d*)?)?", value
            )
            if not match:
                return None
            numbers = tuple(int(part) for part in match.group(1).split("."))
            suffix = (match.group(2) or "").lower()
            suffix_number = int(match.group(3) or 0)
            # Stable release is newer than any prerelease with same numeric core.
            return numbers, (1 if not suffix else 0), suffix, suffix_number

        left, right = parts(local), parts(latest)
        if left is None or right is None:
            return None
        max_len = max(len(left[0]), len(right[0]))
        left_key = left[0] + (0,) * (max_len - len(left[0]))
        right_key = right[0] + (0,) * (max_len - len(right[0]))
        left_full = (left_key, left[1], left[2], left[3])
        right_full = (right_key, right[1], right[2], right[3])
        return (left_full > right_full) - (left_full < right_full)

    def check_flowseal_updates(self, silent=False):
        """Compare the installed Flowseal marker with the latest stable GitHub release."""
        if self.update_check_button is not None:
            self.update_check_button.configure(state="disabled", text="Проверяем…")
        self.update_check_status = "Подключаемся к GitHub…"
        if self.update_status_label is not None:
            self.update_status_label.configure(text=self.update_check_status, text_color=MUTED)

        local_version = self.detect_installed_flowseal_version()
        self.installed_flowseal_version = local_version

        def worker():
            try:
                request = Request(
                    self.FLOWSEAL_RELEASE_API,
                    headers={"Accept": "application/vnd.github+json",
                             "User-Agent": "Flowseal-Manager/2.6"}
                )
                with urlopen(request, timeout=12) as response:
                    payload = json.loads(response.read().decode("utf-8"))
                tag = str(payload.get("tag_name", "")).strip()
                name = str(payload.get("name") or tag).strip()
                html_url = str(payload.get("html_url") or self.FLOWSEAL_RELEASES_URL)
                published = str(payload.get("published_at", ""))[:10]
                if not tag:
                    raise ValueError("GitHub не вернул номер версии релиза")
                comparison = self.compare_flowseal_versions(local_version, tag) if local_version else None
                result = {"tag": tag, "name": name, "url": html_url,
                          "published": published, "comparison": comparison,
                          "local_version": local_version}
                self.after(0, lambda: self._finish_update_check(result, None, silent))
            except Exception as exc:
                logging.exception("Flowseal update check failed")
                self.after(0, lambda error=str(exc): self._finish_update_check(None, error, silent))

        threading.Thread(target=worker, daemon=True, name="FlowsealUpdateCheck").start()

    def _finish_update_check(self, result, error, silent):
        if self.update_check_button is not None:
            self.update_check_button.configure(state="normal", text="Проверить обновления")
        if error:
            local = self.installed_flowseal_version or "не определена"
            self.update_check_status = (
                f"Установленная версия: {local}\n"
                "Не удалось получить последнюю версию GitHub. Проверь подключение к интернету."
            )
            if self.update_status_label is not None:
                self.update_status_label.configure(text=self.update_check_status, text_color=YELLOW)
            if not silent:
                messagebox.showwarning(APP_NAME, self.update_check_status + "\n\n" + error)
            return

        self.latest_release = result
        local = result.get("local_version")
        latest = result["tag"]
        comparison = result.get("comparison")
        if local is None:
            status = "Не удалось определить установленную версию"
            color = YELLOW
        elif comparison is None:
            status = "Не удалось сравнить номера версий"
            color = YELLOW
        elif comparison == 0:
            status = "У тебя установлена актуальная версия"
            color = GREEN
        elif comparison < 0:
            status = "Доступно обновление Flowseal"
            color = YELLOW
        else:
            status = "Установленная версия новее последнего стабильного релиза"
            color = GREEN

        lines = [f"Установленная версия: {local or 'не определена'}",
                 f"Последняя стабильная версия: {latest}", status]
        if result.get("published"):
            lines.append(f"Дата релиза: {result['published']}")
        self.update_check_status = "\n".join(lines)
        if self.update_status_label is not None:
            self.update_status_label.configure(text=self.update_check_status, text_color=color)
        logging.info("Flowseal version comparison: local=%s latest=%s result=%s",
                     local, latest, comparison)
        if not silent:
            messagebox.showinfo(
                APP_NAME,
                self.update_check_status + "\n\n"
                "Скачивание и установка остаются ручными. Менеджер не изменяет файлы Flowseal."
            )

    def open_flowseal_releases(self):
        url = self.latest_release.get("url") if self.latest_release else self.FLOWSEAL_RELEASES_URL
        try:
            webbrowser.open(url)
        except Exception:
            logging.exception("Cannot open Flowseal releases page")
            messagebox.showerror(APP_NAME, "Не удалось открыть страницу релизов GitHub.")

    # ---------- strategies / domains ----------
    def get_strategies(self):
        try:
            return sorted([
                p.name for p in FLOWSEAL_DIR.iterdir()
                if p.is_file() and p.suffix.lower() == ".bat"
                and p.name.lower() != "service.bat"
            ], key=str.casefold)
        except Exception:
            logging.exception("Strategy scanning failed")
            return []

    def read_domains(self):
        result = []
        try:
            if DOMAIN_LIST.exists():
                with open(DOMAIN_LIST, "r", encoding="utf-8-sig") as f:
                    for line in f:
                        item = line.strip()
                        if not item or item.startswith("#"):
                            continue
                        domain = normalize_domain(item)
                        if domain and domain not in result:
                            result.append(domain)
        except Exception:
            logging.exception("Domain list reading failed")
        return result

    def add_domain(self, raw):
        domain = normalize_domain(raw)
        if not domain:
            self.notify_user("Введи корректный домен.")
            return False
        if not DOMAIN_LIST.is_file():
            self.notify_user("Файл lists/list-general.txt не найден.")
            return False
        existing = set(self.read_domains())
        if domain in existing:
            self.notify_user(f"{domain} уже есть в списке.")
            return False
        try:
            with open(DOMAIN_LIST, "a", encoding="utf-8") as f:
                if DOMAIN_LIST.stat().st_size:
                    f.write("\n")
                f.write(domain)
            self.domains = self.read_domains()
            self.add_event(f"Добавлен домен: {domain}")
            self.notify_user(f"Домен добавлен: {domain}")
            # Match the original behavior: restart the selected strategy after list update.
            if self.selected_strategy and self.is_running():
                threading.Thread(
                    target=self.start_strategy, args=(self.selected_strategy,), daemon=True
                ).start()
            self.safe_ui(lambda: self.show_page("Домены"))
            self.safe_ui(self.refresh_all)
            return True
        except Exception:
            logging.exception("Domain add failed")
            self.notify_user("Ошибка добавления домена. Проверь manager.log.")
            return False

    def remove_domain(self, domain):
        try:
            lines = DOMAIN_LIST.read_text(encoding="utf-8-sig").splitlines()
            kept = []
            for line in lines:
                stripped = line.strip()
                normalized = normalize_domain(stripped) if stripped and not stripped.startswith("#") else None
                if normalized != domain:
                    kept.append(line)
            DOMAIN_LIST.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
            self.domains = self.read_domains()
            self.add_event(f"Удалён домен: {domain}")
            self.show_page("Домены")
            self.refresh_all()
        except Exception:
            logging.exception("Domain removal failed")
            messagebox.showerror(APP_NAME, "Не удалось удалить домен. Проверь manager.log.")

    # ---------- process and WinDivert management ----------
    def is_our_winws(self, process):
        """Identify Flowseal by executable name, validating its path when available.

        Windows may deny access to Process.exe even for a process started by our
        own BAT file. In that case, an exact winws2.exe name match is accepted;
        if Windows does provide a path, it must point to this installation.
        """
        try:
            info = getattr(process, "info", {}) or {}
            name = (info.get("name") or "").lower()
            if name != "winws2.exe":
                return False

            executable = info.get("exe")
            if executable:
                try:
                    actual = os.path.normcase(os.path.abspath(executable))
                    expected = os.path.normcase(os.path.abspath(str(WINWS_EXE)))
                    if actual != expected:
                        logging.debug(
                            "Ignoring winws2.exe PID %s at unexpected path: %s",
                            info.get("pid"), executable
                        )
                        return False
                    return True
                except (OSError, TypeError, ValueError):
                    logging.debug(
                        "Could not normalize executable path for PID %s; "
                        "accepting exact process name",
                        info.get("pid")
                    )
                    return True

            # Access to the image path can be restricted by Windows.
            logging.info(
                "Executable path unavailable for winws2.exe PID %s; "
                "accepting exact process-name match",
                info.get("pid")
            )
            return True
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            return False
        except psutil.AccessDenied:
            # process_iter already supplied the exact image name; retain it
            # rather than incorrectly reporting that the process is absent.
            logging.info("Access denied while inspecting winws2.exe; retaining name match")
            return (getattr(process, "info", {}).get("name") or "").lower() == "winws2.exe"
        except Exception:
            logging.exception("Unexpected error while identifying winws2.exe")
            return False

    def get_winws_processes(self):
        result = []
        for process in psutil.process_iter(["pid", "name", "exe", "memory_info"]):
            try:
                if self.is_our_winws(process):
                    result.append(process)
            except (psutil.NoSuchProcess, psutil.ZombieProcess, psutil.AccessDenied):
                continue
        return result

    def is_running(self):
        return bool(self.get_winws_processes())

    def stop_winws(self):
        processes = self.get_winws_processes()
        for process in processes:
            try:
                process.terminate()
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                pass
            except Exception:
                logging.exception("Process terminate failed")
        if processes:
            _, alive = psutil.wait_procs(processes, timeout=3)
            for process in alive:
                try:
                    process.kill()
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
                except Exception:
                    logging.exception("Process kill failed")
        logging.info("winws2.exe stop sequence completed")

    def get_windivert_services(self):
        services = set()
        try:
            result = subprocess.run(
                ["sc.exe", "query", "type=", "driver", "state=", "all"],
                capture_output=True, text=True, encoding="cp866", errors="replace",
                creationflags=CREATE_NO_WINDOW, timeout=10
            )
            for line in (result.stdout or "").splitlines():
                match = re.search(r"SERVICE_NAME:\s*(\S+)", line, re.IGNORECASE)
                if match and "windivert" in match.group(1).lower():
                    services.add(match.group(1))
        except Exception:
            logging.exception("WinDivert service enumeration failed")
        return services

    def get_running_windivert_services(self):
        running = set()
        for service in self.get_windivert_services():
            try:
                result = subprocess.run(
                    ["sc.exe", "query", service], capture_output=True, text=True,
                    encoding="cp866", errors="replace", creationflags=CREATE_NO_WINDOW,
                    timeout=5
                )
                if re.search(r"STATE\s*:\s*4", result.stdout or ""):
                    running.add(service)
            except Exception:
                logging.exception("Service state check failed: %s", service)
        return running

    def stop_windivert_services(self):
        for service in self.get_running_windivert_services():
            try:
                subprocess.run(
                    ["sc.exe", "stop", service], capture_output=True, text=True,
                    creationflags=CREATE_NO_WINDOW, timeout=10
                )
                logging.info("Stop requested for service: %s", service)
            except Exception:
                logging.exception("Cannot stop service: %s", service)

    def start_strategy(self, strategy=None):
        if self.stopping:
            return
        strategy = strategy or self.selected_strategy
        if not strategy:
            self.notify_user("Сначала выбери стратегию.")
            return
        strategy_path = FLOWSEAL_DIR / strategy
        if (not strategy_path.is_file() or strategy_path.suffix.lower() != ".bat"
                or strategy_path.name.lower() == "service.bat"):
            self.notify_user("Файл стратегии не найден.")
            return
        if not self.strategy_lock.acquire(blocking=False):
            logging.info("Strategy operation already in progress")
            return
        launcher_path = None
        launcher_process = None
        try:
            logging.info("Starting strategy: %s", strategy)
            was_running = self.is_running()
            self.stop_winws()
            # Retain original cleanup behavior when changing/restarting strategies.
            self.stop_windivert_services()
            self.selected_strategy = strategy
            self.save_config()
            if not BIN_DIR.is_dir() or not WINWS_EXE.is_file():
                self.notify_user("Не найден bin/winws2.exe.")
                logging.error("winws2.exe not found")
                return
            if not DOMAIN_LIST.is_file():
                self.notify_user("Не найден lists/list-general.txt.")
                logging.error("Domain list not found")
                return
            # Flowseal BATs commonly use `start ... /min winws2.exe`, which
            # creates a separate minimized console/taskbar button. Make a
            # temporary copy beside the original BAT and change only that
            # launch line to `start "" /b ...`. The same-folder copy preserves
            # %~dp0 and all relative Flowseal paths; the official BAT is untouched.
            launcher_path = make_hidden_strategy_launcher(strategy_path)
            command = [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c", str(launcher_path)]
            startup_info = subprocess.STARTUPINFO()
            startup_info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startup_info.wShowWindow = 0  # SW_HIDE

            launcher_process = subprocess.Popen(
                command, cwd=str(FLOWSEAL_DIR), creationflags=CREATE_NO_WINDOW,
                startupinfo=startup_info,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            if launcher_path != strategy_path:
                threading.Thread(
                    target=cleanup_hidden_launcher_after_exit,
                    args=(launcher_process, launcher_path),
                    daemon=True
                ).start()
            for _ in range(15):
                if self.stopping:
                    return
                time.sleep(1)
                if self.is_running():
                    self.session_started = time.time()
                    self.session_elapsed_before = 0
                    self.stats["launches"] = self.stats.get("launches", 0) + 1
                    self.add_event(f"Стратегия запущена: {strategy}")
                    self.notify_user(f"Работает: {strategy}")
                    self.safe_ui(self.refresh_all)
                    return
            if self.is_running():
                self.session_started = time.time()
                self.stats["launches"] = self.stats.get("launches", 0) + 1
                self.add_event(f"Стратегия запущена: {strategy}")
                self.notify_user(f"Запущено: {strategy}")
            else:
                logging.warning("winws2.exe not detected after starting %s", strategy)
                self.add_event(f"Не удалось подтвердить запуск: {strategy}")
                self.notify_user("winws2.exe не обнаружен. Проверь manager.log и BAT-файл.")
            self.safe_ui(self.refresh_all)
        except Exception:
            logging.exception("Strategy start failed")
            self.notify_user("Ошибка запуска стратегии. Проверь manager.log.")
        finally:
            self.strategy_lock.release()

    def stop_all(self, event=True):
        was_running = self.is_running()
        self.stop_winws()
        self.stop_windivert_services()
        if self.session_started:
            elapsed = max(0, int(time.time() - self.session_started))
            self.stats["last_session_seconds"] = elapsed
            self.stats["total_runtime_seconds"] = self.stats.get("total_runtime_seconds", 0) + elapsed
            self.session_started = None
            self.session_elapsed_before = 0
            self.save_stats()
        if event and was_running:
            self.add_event("Работа остановлена")
        self.safe_ui(self.refresh_all)

    def toggle(self):
        if self.stopping:
            return
        if self.is_running():
            threading.Thread(target=self.stop_all, daemon=True).start()
        elif self.selected_strategy:
            threading.Thread(target=self.start_strategy, args=(self.selected_strategy,), daemon=True).start()
        else:
            messagebox.showwarning(APP_NAME, "Сначала выбери стратегию.")
            self.show_page("Стратегии")

    # ---------- notifications / tray ----------
    def notify_user(self, message):
        logging.info("Notification: %s", message)
        if self.tray_icon:
            try:
                self.tray_icon.notify(message, APP_NAME)
            except Exception:
                logging.exception("Tray notification failed")
        else:
            self.safe_ui(lambda: self.footer_label.configure(text=message) if hasattr(self, "footer_label") else None)

    @staticmethod
    def make_tray_image(color=(85, 184, 213, 255)):
        if APP_ICON.is_file():
            try:
                with Image.open(APP_ICON) as icon_image:
                    return icon_image.convert("RGBA").resize(
                        (64, 64), Image.Resampling.LANCZOS
                    )
            except Exception:
                logging.exception("Could not load Flowseal tray icon; using fallback")
        image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.ellipse((5, 5, 59, 59), fill=color, outline=(255, 255, 255, 255), width=3)
        draw.ellipse((19, 19, 45, 45), fill=(255, 255, 255, 255))
        return image

    def start_tray(self):
        if self.tray_thread and self.tray_thread.is_alive():
            return
        def show_app(icon, item):
            self.safe_ui(lambda: (self.deiconify(), self.lift()))
        def toggle_app(icon, item):
            self.toggle()
        def add_clipboard(icon, item):
            try:
                value = pyperclip.paste()
            except Exception:
                value = ""
            self.safe_ui(lambda: self.add_domain(value))
        def quit_app(icon, item):
            self.safe_ui(self.exit_app)
        menu = pystray.Menu(
            pystray.MenuItem("Открыть ZapretDesk", show_app, default=True),
            pystray.MenuItem("Включить / выключить", toggle_app),
            pystray.MenuItem("Добавить домен из буфера", add_clipboard),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Выход", quit_app)
        )
        self.tray_icon = pystray.Icon(APP_NAME, self.make_tray_image(), APP_NAME, menu)
        def run():
            try:
                self.tray_icon.run()
            except Exception:
                logging.exception("Tray loop failed")
        self.tray_thread = threading.Thread(target=run, daemon=True)
        self.tray_thread.start()

    def hide_to_tray(self):
        self.withdraw()
        self.footer_label.configure(text="ZapretDesk  •  Работает в системном трее")

    def exit_app(self):
        if self.closing:
            return
        self.closing = True
        self.stopping = True
        def cleanup():
            try:
                self.stop_all(event=False)
            finally:
                if self.tray_icon:
                    try:
                        self.tray_icon.stop()
                    except Exception:
                        logging.exception("Tray stop failed")
                self.safe_ui(self.destroy)
        threading.Thread(target=cleanup, daemon=True).start()

    def safe_ui(self, callback):
        try:
            if self.winfo_exists():
                self.after(0, callback)
        except Exception:
            pass

    # ---------- UI ----------
    def build_shell(self):
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        top = ctk.CTkFrame(self, fg_color=BG, corner_radius=0, height=58)
        top.grid(row=0, column=0, sticky="ew", padx=18, pady=(10, 4))
        top.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(top, text="▦  ZapretDesk", font=ctk.CTkFont(size=19, weight="bold"),
                     text_color=TEXT).grid(row=0, column=0, padx=(8, 28), pady=12)
        nav = ctk.CTkFrame(top, fg_color="transparent")
        nav.grid(row=0, column=1, sticky="w")
        for page in ["Обзор", "Стратегии", "Домены", "Производительность", "Статистика", "Журнал", "Настройки"]:
            ctk.CTkButton(nav, text=page, width=0, height=34, fg_color="transparent",
                          hover_color=PANEL, text_color=MUTED, corner_radius=7,
                          command=lambda p=page: self.show_page(p)).pack(side="left", padx=2)

        self.metrics = ctk.CTkFrame(self, fg_color="transparent")
        self.metrics.grid(row=1, column=0, sticky="ew", padx=18, pady=(4, 10))
        for i in range(5):
            self.metrics.grid_columnconfigure(i, weight=1, uniform="metric")
        self.metric_values = {}
        defs = [
            ("СОСТОЯНИЕ", "status", "Проверка…", BLUE),
            ("ПРОЦЕСС", "process", "winws2.exe", TEXT),
            ("СТРАТЕГИЯ", "strategy", "Не выбрана", TEXT),
            ("ДОМЕНЫ", "domains", "0", TEXT),
            ("СЕССИЯ", "session", "—", TEXT),
        ]
        for i, (label, key, value, accent) in enumerate(defs):
            card = ctk.CTkFrame(self.metrics, fg_color=PANEL, border_color=BORDER,
                                border_width=1, corner_radius=9, height=92)
            card.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 5, 5 if i < 4 else 0))
            ctk.CTkLabel(card, text=f"●  {label}", text_color=accent,
                         font=ctk.CTkFont(size=10, weight="bold")).pack(anchor="w", padx=14, pady=(13, 5))
            val = ctk.CTkLabel(card, text=value, text_color=TEXT,
                               font=ctk.CTkFont(size=19, weight="bold"))
            val.pack(anchor="w", padx=14)
            self.metric_values[key] = val

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=2, column=0, sticky="nsew", padx=18, pady=(0, 12))
        body.grid_columnconfigure(0, weight=1)
        body.grid_columnconfigure(1, weight=0, minsize=265)
        body.grid_rowconfigure(0, weight=1)
        self.content = ctk.CTkFrame(body, fg_color=PANEL_ALT, corner_radius=10,
                                    border_width=1, border_color=BORDER)
        self.content.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
        self.content.grid_columnconfigure(0, weight=1)
        self.content.grid_rowconfigure(1, weight=1)
        self.sidebar = ctk.CTkFrame(body, fg_color=PANEL, corner_radius=10,
                                   border_width=1, border_color=BORDER, width=265)
        self.sidebar.grid(row=0, column=1, sticky="nsew")
        self.sidebar.grid_propagate(False)
        ctk.CTkLabel(self.sidebar, text="▣  Сведения", text_color=TEXT,
                     font=ctk.CTkFont(size=17, weight="bold")).pack(anchor="w", padx=17, pady=(18, 16))
        self.side_status = ctk.CTkLabel(self.sidebar, text="", text_color=MUTED,
                                        justify="left", anchor="w", wraplength=220)
        self.side_status.pack(anchor="w", padx=17, pady=(0, 16))
        self.side_admin = ctk.CTkLabel(self.sidebar, text="", text_color=MUTED)
        self.side_admin.pack(anchor="w", padx=17, pady=8)
        ctk.CTkFrame(self.sidebar, height=1, fg_color=BORDER).pack(fill="x", padx=16, pady=12)
        ctk.CTkLabel(self.sidebar, text="БЫСТРЫЕ ДЕЙСТВИЯ", text_color=MUTED,
                     font=ctk.CTkFont(size=10, weight="bold")).pack(anchor="w", padx=17, pady=(3, 10))
        ctk.CTkButton(self.sidebar, text="Запустить / остановить", height=38,
                      fg_color="#34434A", hover_color="#40545D", command=self.toggle).pack(fill="x", padx=15, pady=4)
        ctk.CTkButton(self.sidebar, text="Добавить домен из буфера", height=36,
                      fg_color="#34363A", hover_color="#414348", command=self.add_from_clipboard).pack(fill="x", padx=15, pady=4)
        ctk.CTkButton(self.sidebar, text="Обновить данные", height=36,
                      fg_color="#34363A", hover_color="#414348", command=self.refresh_all).pack(fill="x", padx=15, pady=4)

        footer = ctk.CTkFrame(self, fg_color="#1B1C1F", corner_radius=0, height=30)
        footer.grid(row=3, column=0, sticky="ew")
        self.footer_label = ctk.CTkLabel(footer, text="ZapretDesk  •  Готов к работе",
                                         text_color=MUTED, font=ctk.CTkFont(size=11))
        self.footer_label.pack(side="left", padx=18, pady=5)
        self.admin_label = ctk.CTkLabel(footer,
            text="●  Администратор" if is_admin() else "●  Без прав администратора",
            text_color=GREEN if is_admin() else YELLOW, font=ctk.CTkFont(size=11))
        self.admin_label.pack(side="right", padx=18)

    def clear_content(self):
        for child in self.content.winfo_children():
            child.destroy()

    def section_title(self, title, subtitle=None):
        head = ctk.CTkFrame(self.content, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", padx=22, pady=(18, 0))
        head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(head, text=title, text_color=TEXT,
                     font=ctk.CTkFont(size=22, weight="bold")).grid(row=0, column=0, sticky="w")
        if subtitle:
            ctk.CTkLabel(head, text=subtitle, text_color=MUTED,
                         font=ctk.CTkFont(size=12)).grid(row=1, column=0, sticky="w", pady=(2, 0))

    def show_page(self, page):
        self.current_page = page
        self.clear_content()
        pages = {
            "Обзор": self.page_overview,
            "Стратегии": self.page_strategies,
            "Домены": self.page_domains,
            "Производительность": self.page_performance,
            "Статистика": self.page_statistics,
            "Журнал": self.page_log,
            "Настройки": self.page_settings
        }
        pages.get(page, self.page_overview)()

    def info_card(self, parent, row, col, label, value, hint):
        card = ctk.CTkFrame(parent, fg_color=PANEL, corner_radius=9,
                            border_width=1, border_color=BORDER, height=112)
        card.grid(row=row, column=col, sticky="ew", padx=5, pady=5)
        ctk.CTkLabel(card, text=label, text_color=MUTED,
                     font=ctk.CTkFont(size=10, weight="bold")).pack(anchor="w", padx=15, pady=(14, 5))
        ctk.CTkLabel(card, text=value, text_color=TEXT,
                     font=ctk.CTkFont(size=19, weight="bold")).pack(anchor="w", padx=15)
        ctk.CTkLabel(card, text=hint, text_color=MUTED,
                     font=ctk.CTkFont(size=11)).pack(anchor="w", padx=15, pady=(3, 10))

    def page_overview(self):
        self.section_title("Обзор", "Состояние Flowseal и основные показатели")
        wrap = ctk.CTkFrame(self.content, fg_color="transparent")
        wrap.grid(row=1, column=0, sticky="nsew", padx=20, pady=(12, 20))
        wrap.grid_columnconfigure((0, 1), weight=1)
        self.info_card(wrap, 0, 0, "ТЕКУЩАЯ СТРАТЕГИЯ", self.selected_strategy or "Не выбрана", "Активный BAT-файл")
        self.info_card(wrap, 0, 1, "ДОМЕНЫ В СПИСКЕ", str(len(self.domains)), "list-general.txt")
        self.info_card(wrap, 1, 0, "ВСЕГО ЗАПУСКОВ", str(self.stats.get("launches", 0)), "Успешно обнаруженный winws2.exe")
        self.info_card(wrap, 1, 1, "ПЕРЕКЛЮЧЕНИЙ", str(self.stats.get("switches", 0)), "Смена стратегии")
        activity = ctk.CTkFrame(wrap, fg_color=PANEL, corner_radius=9, border_width=1, border_color=BORDER)
        activity.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ctk.CTkLabel(activity, text="Последние события", text_color=TEXT,
                     font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", padx=15, pady=(13, 8))
        events = self.stats.get("events", [])[:4]
        if not events:
            ctk.CTkLabel(activity, text="Пока нет событий.", text_color=MUTED).pack(anchor="w", padx=15, pady=(0, 14))
        for event in events:
            ctk.CTkLabel(activity, text=f'{event.get("time","")}   {event.get("message","")}',
                         text_color=MUTED, anchor="w").pack(fill="x", padx=15, pady=4)

    def page_strategies(self):
        self.section_title("Стратегии", "Выбери BAT-файл для запуска Flowseal")
        area = ctk.CTkScrollableFrame(self.content, fg_color="transparent")
        area.grid(row=1, column=0, sticky="nsew", padx=16, pady=(12, 18))
        self.strategies = self.get_strategies()
        if not self.strategies:
            ctk.CTkLabel(area, text="BAT-стратегии не найдены.", text_color=MUTED).pack(anchor="w", padx=8, pady=15)
        for name in self.strategies:
            row = ctk.CTkFrame(area, fg_color=PANEL, corner_radius=8, border_width=1, border_color=BORDER)
            row.pack(fill="x", pady=4)
            ctk.CTkLabel(row, text="▤", text_color=BLUE, font=ctk.CTkFont(size=20)).pack(side="left", padx=14, pady=12)
            ctk.CTkLabel(row, text=name, text_color=TEXT).pack(side="left", padx=4)
            selected = name == self.selected_strategy
            ctk.CTkButton(row, text="Выбрана" if selected else "Запустить", width=105, height=30,
                          fg_color="#34434A" if selected else "#34363A",
                          command=lambda n=name: self.choose_strategy(n)).pack(side="right", padx=10, pady=8)

    def choose_strategy(self, name):
        if name not in self.get_strategies():
            messagebox.showerror(APP_NAME, "Файл стратегии больше не найден.")
            return
        old = self.selected_strategy
        self.selected_strategy = name
        if old and old != name:
            self.stats["switches"] = self.stats.get("switches", 0) + 1
            self.save_stats()
        self.save_config()
        self.show_page("Стратегии")
        self.refresh_all()
        threading.Thread(target=self.start_strategy, args=(name,), daemon=True).start()

    def page_domains(self):
        self.section_title("Домены", "Управление списком lists/list-general.txt")
        area = ctk.CTkFrame(self.content, fg_color="transparent")
        area.grid(row=1, column=0, sticky="nsew", padx=20, pady=(12, 18))
        area.grid_columnconfigure(0, weight=1)
        area.grid_rowconfigure(2, weight=1)
        entry = ctk.CTkEntry(area, placeholder_text="example.com", height=38)
        entry.grid(row=0, column=0, sticky="ew", padx=(0, 8), pady=(0, 12))
        ctk.CTkButton(area, text="Добавить", width=110, height=38,
                      command=lambda: self.add_domain(entry.get())).grid(row=0, column=1, pady=(0, 12))
        search = ctk.CTkEntry(area, placeholder_text="Поиск по доменам…", height=34)
        search.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        listing = ctk.CTkScrollableFrame(area, fg_color=PANEL, corner_radius=8)
        listing.grid(row=2, column=0, columnspan=2, sticky="nsew")
        def populate(*_):
            for w in listing.winfo_children():
                w.destroy()
            query = search.get().lower()
            matches = [d for d in self.domains if query in d.lower()]
            for domain in matches:
                line = ctk.CTkFrame(listing, fg_color="transparent")
                line.pack(fill="x", padx=6, pady=2)
                ctk.CTkLabel(line, text=domain, text_color=TEXT).pack(side="left", padx=8, pady=7)
                ctk.CTkButton(line, text="Удалить", width=70, height=27,
                              fg_color="#493235", hover_color="#604047",
                              command=lambda d=domain: self.confirm_remove_domain(d)).pack(side="right", padx=6)
            if not matches:
                ctk.CTkLabel(listing, text="Ничего не найдено", text_color=MUTED).pack(pady=12)
        search.bind("<KeyRelease>", populate)
        populate()

    def confirm_remove_domain(self, domain):
        if messagebox.askyesno(APP_NAME, f"Удалить {domain} из списка?"):
            self.remove_domain(domain)

    def add_from_clipboard(self):
        try:
            self.add_domain(pyperclip.paste())
        except Exception:
            logging.exception("Clipboard read failed")
            self.notify_user("Не удалось прочитать буфер обмена.")

    def page_performance(self):
        self.section_title("Производительность", "Показатели обнаруженного процесса winws2.exe")
        area = ctk.CTkFrame(self.content, fg_color="transparent")
        area.grid(row=1, column=0, sticky="nsew", padx=22, pady=12)
        processes = self.get_winws_processes()
        pid, memory = "—", 0.0
        if processes:
            try:
                pid = str(processes[0].pid)
                memory = processes[0].memory_info().rss / (1024 * 1024)
            except Exception:
                pass
        self.info_card(area, 0, 0, "PID ПРОЦЕССА", pid, "winws2.exe")
        self.info_card(area, 0, 1, "ПАМЯТЬ", f"{memory:.1f} MB", "Текущий RSS")
        runtime = int(self.stats.get("total_runtime_seconds", 0))
        ctk.CTkLabel(area, text=f"Накопленное время работы: {self.format_duration(runtime)}",
                     text_color=MUTED).grid(row=1, column=0, columnspan=2, sticky="w", padx=8, pady=18)
        ctk.CTkLabel(area, text="Сетевой трафик и системная нагрузка не измеряются этим приложением.",
                     text_color=MUTED).grid(row=2, column=0, columnspan=2, sticky="w", padx=8)

    def page_statistics(self):
        self.section_title("Статистика", "История работы ZapretDesk на этом компьютере")
        area = ctk.CTkFrame(self.content, fg_color="transparent")
        area.grid(row=1, column=0, sticky="nsew", padx=20, pady=(12, 18))
        area.grid_columnconfigure((0, 1), weight=1)

        completed_runtime = int(self.stats.get("total_runtime_seconds", 0))
        active_runtime = int(time.time() - self.session_started) if self.session_started else 0
        total_runtime = completed_runtime + max(0, active_runtime)
        launches = int(self.stats.get("launches", 0))
        switches = int(self.stats.get("switches", 0))
        last_session = int(self.stats.get("last_session_seconds", 0))
        average_session = int(completed_runtime / max(1, launches - (1 if self.session_started else 0)))

        self.info_card(area, 0, 0, "ВСЕГО ЗАПУСКОВ", str(launches), "Успешно обнаруженные запуски")
        self.info_card(area, 0, 1, "ПЕРЕКЛЮЧЕНИЙ", str(switches), "Смена выбранной стратегии")
        self.info_card(area, 1, 0, "ОБЩЕЕ ВРЕМЯ РАБОТЫ", self.format_duration(total_runtime),
                       "Включая текущую сессию")
        self.info_card(area, 1, 1, "ПОСЛЕДНЯЯ СЕССИЯ", self.format_duration(last_session),
                       "Последний завершённый запуск")

        avg_card = ctk.CTkFrame(area, fg_color=PANEL, corner_radius=9,
                                border_width=1, border_color=BORDER)
        avg_card.grid(row=2, column=0, columnspan=2, sticky="ew", padx=5, pady=5)
        ctk.CTkLabel(avg_card, text="СРЕДНЯЯ ДЛИТЕЛЬНОСТЬ СЕССИИ", text_color=MUTED,
                     font=ctk.CTkFont(size=10, weight="bold")).pack(anchor="w", padx=15, pady=(12, 4))
        ctk.CTkLabel(avg_card, text=self.format_duration(average_session), text_color=TEXT,
                     font=ctk.CTkFont(size=19, weight="bold")).pack(anchor="w", padx=15, pady=(0, 12))

        chart_card = ctk.CTkFrame(area, fg_color=PANEL, corner_radius=9,
                                  border_width=1, border_color=BORDER)
        chart_card.grid(row=3, column=0, columnspan=2, sticky="ew", padx=5, pady=(12, 5))
        header = ctk.CTkFrame(chart_card, fg_color="transparent")
        header.pack(fill="x", padx=15, pady=(12, 4))
        ctk.CTkLabel(header, text="Активность запусков", text_color=TEXT,
                     font=ctk.CTkFont(size=14, weight="bold")).pack(side="left")
        period = ctk.CTkSegmentedButton(
            header, values=["7 дней", "30 дней"],
            command=lambda value: self.draw_stats_activity(value)
        )
        period.set("7 дней")
        period.pack(side="right")
        self.stats_period = "7 дней"
        self.stats_canvas = tk.Canvas(chart_card, height=210, background=PANEL,
                                      highlightthickness=0, bd=0)
        self.stats_canvas.pack(fill="both", expand=True, padx=12, pady=(2, 12))
        self.stats_canvas.bind("<Configure>", lambda _event: self.draw_stats_activity(self.stats_period))
        self.draw_stats_activity("7 дней")

        ctk.CTkLabel(area,
            text="История строится по сохранённым событиям журнала. Данные до установки статистики задним числом не восстанавливаются.",
            text_color=MUTED, wraplength=760, justify="left",
            font=ctk.CTkFont(size=10)).grid(row=4, column=0, columnspan=2, sticky="w", padx=6, pady=8)

    def draw_stats_activity(self, period):
        self.stats_period = period
        canvas = getattr(self, "stats_canvas", None)
        if not canvas or not canvas.winfo_exists():
            return
        canvas.delete("all")
        days = 7 if period == "7 дней" else 30
        today = datetime.date.today()
        counts = {}
        for event in self.stats.get("events", []):
            if not isinstance(event, dict):
                continue
            message = str(event.get("message", ""))
            if not message.startswith("Стратегия запущена:"):
                continue
            try:
                day = datetime.datetime.strptime(event.get("date", ""), "%d.%m.%Y").date()
                age = (today - day).days
                if 0 <= age < days:
                    counts[day] = counts.get(day, 0) + 1
            except (TypeError, ValueError):
                continue

        width = max(canvas.winfo_width(), 420)
        height = max(canvas.winfo_height(), 190)
        left, right, top, bottom = 38, width - 12, 12, height - 30
        plot_h = bottom - top
        values = [counts.get(today - datetime.timedelta(days=days - 1 - i), 0)
                  for i in range(days)]
        max_count = max(values) if values else 0
        scale = max(1, max_count)
        for tick in range(4):
            value = round(scale * tick / 3)
            y = bottom - plot_h * tick / 3
            canvas.create_line(left, y, right, y, fill="#3A3B3F", dash=(2, 4))
            canvas.create_text(left - 8, y, text=str(value), fill="#96989D",
                               anchor="e", font=("Segoe UI", 8))
        slot = (right - left) / days
        bar_width = max(2, slot * 0.62)
        for i, value in enumerate(values):
            x = left + slot * i + (slot - bar_width) / 2
            bar_h = plot_h * value / scale if value else 0
            if value:
                canvas.create_rectangle(x, bottom - bar_h, x + bar_width, bottom,
                                        fill="#78B995", outline="")
        canvas.create_text(left, height - 8, text=(today - datetime.timedelta(days=days - 1)).strftime("%d.%m"),
                           fill="#96989D", anchor="w", font=("Segoe UI", 8))
        canvas.create_text(right, height - 8, text=today.strftime("%d.%m"),
                           fill="#96989D", anchor="e", font=("Segoe UI", 8))
        canvas.create_text((left + right) / 2, height - 8,
                           text=f"Всего запусков: {sum(values)}",
                           fill="#B9BBC1", anchor="center", font=("Segoe UI", 8))

    def page_log(self):
        self.section_title("Журнал", "История действий и событий приложения")
        area = ctk.CTkScrollableFrame(self.content, fg_color=PANEL, corner_radius=8)
        area.grid(row=1, column=0, sticky="nsew", padx=20, pady=(12, 18))
        events = self.stats.get("events", [])
        if not events:
            ctk.CTkLabel(area, text="Журнал пока пуст.", text_color=MUTED).pack(anchor="w", padx=12, pady=12)
        for event in events:
            ctk.CTkLabel(area,
                text=f'{event.get("date","")}  {event.get("time","")}   {event.get("message","")}',
                text_color=TEXT, anchor="w").pack(fill="x", padx=12, pady=5)

    # ---------- configuration backup / restore ----------
    BACKUP_FORMAT_VERSION = 1
    BACKUP_FILES = (
        "config.json",
        "stats.json",
        "lists/list-general.txt",
    )

    def backup_file_path(self, relative):
        if relative == "lists/list-general.txt":
            return DOMAIN_LIST
        return DATA_DIR / relative

    def create_backup(self):
        """Create a portable ZIP containing Manager settings, statistics and domain list."""
        suggested = f"ZapretDesk_backup_{datetime.datetime.now():%Y-%m-%d_%H-%M-%S}.zip"
        target = filedialog.asksaveasfilename(
            title="Сохранить резервную копию",
            defaultextension=".zip",
            initialfile=suggested,
            filetypes=[("ZIP архив", "*.zip")],
        )
        if not target:
            return
        manifest = {
            "application": APP_NAME,
            "backup_format": self.BACKUP_FORMAT_VERSION,
            "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "included": [],
        }
        try:
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for relative in self.BACKUP_FILES:
                    source = self.backup_file_path(relative)
                    if source.is_file():
                        archive.write(source, arcname=relative)
                        manifest["included"].append(relative)
                archive.writestr(
                    "backup_manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2),
                )
            messagebox.showinfo(
                APP_NAME,
                "Резервная копия создана.\n\n"
                "В неё включены настройки Manager, статистика и список доменов.\n"
                "Файлы Flowseal, драйверы и BAT-стратегии не копировались.",
            )
            logging.info("Backup created: %s", target)
        except Exception as exc:
            logging.exception("Backup creation failed")
            messagebox.showerror(APP_NAME, f"Не удалось создать резервную копию:\n{exc}")

    def restore_backup(self):
        """Validate a Manager backup and restore only the fixed allow-list of files."""
        source = filedialog.askopenfilename(
            title="Выбрать резервную копию",
            filetypes=[("ZIP архив", "*.zip")],
        )
        if not source:
            return
        try:
            with zipfile.ZipFile(source, "r") as archive:
                names = set(archive.namelist())
                if "backup_manifest.json" not in names:
                    raise ValueError("В архиве нет манифеста резервной копии.")
                manifest = json.loads(archive.read("backup_manifest.json").decode("utf-8"))
                if manifest.get("application") not in {APP_NAME, "Flowseal Manager"}:
                    raise ValueError("Этот архив создан не ZapretDesk и не совместимая версия Flowseal Manager.")
                if manifest.get("backup_format") != self.BACKUP_FORMAT_VERSION:
                    raise ValueError("Неподдерживаемый формат резервной копии.")
                included = manifest.get("included")
                if not isinstance(included, list) or not included:
                    raise ValueError("В резервной копии нет файлов для восстановления.")
                allowed = set(self.BACKUP_FILES)
                if any(not isinstance(item, str) or item not in allowed for item in included):
                    raise ValueError("Архив содержит неизвестные или запрещённые файлы.")
                for relative in included:
                    if relative not in names:
                        raise ValueError(f"Файл {relative} отсутствует внутри архива.")
                    info = archive.getinfo(relative)
                    if info.file_size > 10 * 1024 * 1024:
                        raise ValueError(f"Файл {relative} превышает допустимый размер.")
                if not messagebox.askyesno(
                    APP_NAME,
                    "Восстановить данные из выбранной копии?\n\n"
                    "Текущие настройки, статистика и список доменов будут заменены "
                    "файлами из архива. Перед заменой Manager создаст аварийную копию "
                    "текущих данных.\n\n"
                    "BAT-стратегии, bin/ и остальные файлы Flowseal не изменяются.",
                ):
                    return

                # Snapshot current data before replacing anything.
                rollback = {}
                for relative in included:
                    current = self.backup_file_path(relative)
                    rollback[relative] = current.read_bytes() if current.is_file() else None

                written = []
                try:
                    for relative in included:
                        destination = self.backup_file_path(relative)
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        payload = archive.read(relative)
                        temp = destination.with_name(destination.name + ".restore_tmp")
                        temp.write_bytes(payload)
                        os.replace(temp, destination)
                        written.append(relative)
                except Exception:
                    # Best-effort rollback if a write fails midway.
                    for relative in written:
                        destination = self.backup_file_path(relative)
                        old = rollback.get(relative)
                        if old is None:
                            try:
                                destination.unlink(missing_ok=True)
                            except Exception:
                                logging.exception("Backup restore rollback cleanup failed")
                        else:
                            temp = destination.with_name(destination.name + ".rollback_tmp")
                            temp.write_bytes(old)
                            os.replace(temp, destination)
                    raise

            self.load_config()
            self.stats = self.load_stats()
            self.refresh_all()
            self.show_page("Настройки")
            logging.info("Backup restored: %s", source)
            messagebox.showinfo(
                APP_NAME,
                "Резервная копия восстановлена.\n\n"
                "Если изменился выбранный список доменов или стратегия, проверь отображение "
                "в приложении. Для полного применения всех данных можно перезапустить Manager.",
            )
        except Exception as exc:
            logging.exception("Backup restore failed")
            messagebox.showerror(APP_NAME, f"Не удалось восстановить резервную копию:\n{exc}")

    def choose_flowseal_directory(self):
        global FLOWSEAL_DIR
        selected = filedialog.askdirectory(
            title="Выбери корневую папку Flowseal",
            initialdir=str(FLOWSEAL_DIR if FLOWSEAL_DIR.exists() else APP_DIR),
            mustexist=True,
        )
        if not selected:
            return
        candidate = Path(selected)
        if not validate_flowseal_directory(candidate):
            messagebox.showerror(
                APP_NAME,
                "В выбранной папке не найдена ожидаемая структура Flowseal.\\n\\n"
                "Нужны папки bin и lists, файл bin\\\\winws2.exe, "
                "файл lists\\\\list-general.txt и BAT-стратегии в корне.",
            )
            return
        if self.is_running():
            messagebox.showwarning(
                APP_NAME,
                "Сначала останови Flowseal, затем меняй папку установки.",
            )
            return

        previous = FLOWSEAL_DIR
        configure_flowseal_directory(candidate)
        self.strategies = self.get_strategies()
        self.domains = self.read_domains()
        if self.selected_strategy not in self.strategies:
            self.selected_strategy = self.strategies[0] if self.strategies else None
        self.save_config()
        self.installed_flowseal_version = self.detect_installed_flowseal_version()
        self.latest_release = None
        self.update_check_status = "Путь изменён. Выполни проверку обновлений."
        if getattr(self, "flowseal_path_label", None) is not None:
            self.flowseal_path_label.configure(text=str(FLOWSEAL_DIR))
        self.refresh_all()
        self.show_page("Настройки")
        logging.info("Flowseal directory changed: %s -> %s", previous, FLOWSEAL_DIR)
        messagebox.showinfo(
            APP_NAME,
            "Папка Flowseal обновлена.\\n\\n"
            "Стратегии, список доменов и проверка версии теперь используют выбранную папку.",
        )

    def page_settings(self):
        self.section_title("Настройки", "Параметры приложения")
        # Settings can exceed the available window height. Keep every card reachable.
        area = ctk.CTkScrollableFrame(
            self.content,
            fg_color="transparent",
            corner_radius=0,
            scrollbar_button_color=PANEL_ALT,
            scrollbar_button_hover_color=BORDER,
        )
        area.grid(row=1, column=0, sticky="nsew", padx=22, pady=12)

        startup_card = ctk.CTkFrame(area, fg_color=PANEL, corner_radius=9,
                                    border_width=1, border_color=BORDER)
        startup_card.pack(fill="x", pady=(4, 14))
        row = ctk.CTkFrame(startup_card, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(14, 5))
        ctk.CTkLabel(row, text="Запуск вместе с Windows", text_color=TEXT,
                     font=ctk.CTkFont(size=14, weight="bold")).pack(side="left")
        self.startup_switch = ctk.CTkSwitch(
            row, text="Включено" if self.startup_enabled else "Выключено",
            command=self.toggle_startup, onvalue=1, offvalue=0
        )
        if self.startup_enabled:
            self.startup_switch.select()
        else:
            self.startup_switch.deselect()
        self.startup_switch.pack(side="right")
        ctk.CTkLabel(
            startup_card,
            text="При входе в Windows откроется только ZapretDesk. Сама стратегия Flowseal автоматически запускаться не будет: её включаешь вручную.",
            text_color=MUTED, wraplength=720, justify="left"
        ).pack(anchor="w", padx=16, pady=(2, 15))

        updates_card = ctk.CTkFrame(area, fg_color=PANEL, corner_radius=9,
                                    border_width=1, border_color=BORDER)
        updates_card.pack(fill="x", pady=(0, 14))
        ctk.CTkLabel(updates_card, text="Обновления Flowseal", text_color=TEXT,
                     font=ctk.CTkFont(size=14, weight="bold")).pack(anchor="w", padx=16, pady=(14, 6))
        self.update_status_label = ctk.CTkLabel(
            updates_card, text=self.update_check_status, text_color=MUTED,
            wraplength=700, justify="left"
        )
        self.update_status_label.pack(anchor="w", padx=16, pady=(0, 10))
        update_actions = ctk.CTkFrame(updates_card, fg_color="transparent")
        update_actions.pack(fill="x", padx=16, pady=(0, 14))
        self.update_check_button = ctk.CTkButton(
            update_actions, text="Проверить обновления", width=190,
            command=lambda: self.check_flowseal_updates(silent=False)
        )
        self.update_check_button.pack(side="left")
        ctk.CTkButton(
            update_actions, text="Открыть релизы GitHub", width=190,
            fg_color=PANEL_ALT, hover_color=BORDER,
            command=self.open_flowseal_releases
        ).pack(side="left", padx=(8, 0))
        ctk.CTkLabel(
            updates_card,
            text="При запуске Manager сравнивает версию из service.bat с последним стабильным релизом GitHub. Скачивание и установка остаются ручными: файлы Flowseal не изменяются автоматически.",
            text_color=MUTED, wraplength=720, justify="left"
        ).pack(anchor="w", padx=16, pady=(0, 14))

        path_card = ctk.CTkFrame(area, fg_color=PANEL, corner_radius=9,
                                 border_width=1, border_color=BORDER)
        path_card.pack(fill="x", pady=(0, 14))
        ctk.CTkLabel(
            path_card, text="Папка Flowseal",
            text_color=TEXT, font=ctk.CTkFont(size=14, weight="bold")
        ).pack(anchor="w", padx=16, pady=(14, 6))
        self.flowseal_path_label = ctk.CTkLabel(
            path_card, text=str(FLOWSEAL_DIR), text_color=MUTED,
            wraplength=760, justify="left"
        )
        self.flowseal_path_label.pack(anchor="w", padx=16, pady=(0, 10))
        ctk.CTkLabel(
            path_card,
            text="Выбери корневую папку Flowseal, где находятся BAT-файлы, service.bat, bin и lists.",
            text_color=MUTED, wraplength=760, justify="left"
        ).pack(anchor="w", padx=16, pady=(0, 10))
        ctk.CTkButton(
            path_card, text="Выбрать папку Flowseal", width=210, height=36,
            command=self.choose_flowseal_directory
        ).pack(anchor="w", padx=16, pady=(0, 14))

        backup_card = ctk.CTkFrame(area, fg_color=PANEL, corner_radius=9,
                                   border_width=1, border_color=BORDER)
        backup_card.pack(fill="x", pady=(0, 14))
        ctk.CTkLabel(
            backup_card, text="Резервное копирование",
            text_color=TEXT, font=ctk.CTkFont(size=14, weight="bold")
        ).pack(anchor="w", padx=16, pady=(14, 6))
        ctk.CTkLabel(
            backup_card,
            text="Сохраняет настройки Manager, статистику и список доменов в ZIP-архив. "
                 "BAT-стратегии, исполняемые файлы и драйверы Flowseal не включаются.",
            text_color=MUTED, wraplength=720, justify="left"
        ).pack(anchor="w", padx=16, pady=(0, 10))
        backup_actions = ctk.CTkFrame(backup_card, fg_color="transparent")
        backup_actions.pack(fill="x", padx=16, pady=(0, 14))
        ctk.CTkButton(
            backup_actions, text="Создать копию", width=170,
            command=self.create_backup
        ).pack(side="left")
        ctk.CTkButton(
            backup_actions, text="Восстановить из копии", width=190,
            fg_color=PANEL_ALT, hover_color=BORDER,
            command=self.restore_backup
        ).pack(side="left", padx=(8, 0))

        ctk.CTkLabel(area, text="ZapretDesk", text_color=TEXT,
                     font=ctk.CTkFont(size=14, weight="bold")).pack(anchor="w", pady=8)
        ctk.CTkLabel(area, text=f"Папка данных: {DATA_DIR}", text_color=MUTED,
                     wraplength=700, justify="left").pack(anchor="w", pady=5)
        ctk.CTkLabel(area, text="Закрытие окна сворачивает приложение в системный трей. Для полного завершения используй пункт «Выход» в меню трея.",
                     text_color=MUTED, wraplength=700, justify="left").pack(anchor="w", pady=5)

    # ---------- status / refresh ----------
    @staticmethod
    def format_duration(seconds):
        seconds = max(0, int(seconds))
        days, seconds = divmod(seconds, 86400)
        hours, seconds = divmod(seconds, 3600)
        minutes, seconds = divmod(seconds, 60)
        return f"{days}д {hours:02}:{minutes:02}:{seconds:02}" if days else f"{hours:02}:{minutes:02}:{seconds:02}"

    def update_sidebar(self):
        running = self.is_running()
        text = (
            f"Состояние: {'Активно' if running else 'Остановлено'}\n\n"
            f"Стратегия: {self.selected_strategy or 'не выбрана'}\n\n"
            f"Процесс: {'winws2.exe найден' if running else 'не обнаружен'}"
        )
        self.side_status.configure(text=text)

    def refresh_all(self):
        self.strategies = self.get_strategies()
        self.domains = self.read_domains()
        self.running = self.is_running()
        self.metric_values["status"].configure(text="Активно" if self.running else "Остановлено",
                                               text_color=GREEN if self.running else RED)
        self.metric_values["process"].configure(text="Обнаружен" if self.running else "Не найден")
        self.metric_values["strategy"].configure(text=self.selected_strategy or "Не выбрана")
        self.metric_values["domains"].configure(text=str(len(self.domains)))
        self.update_sidebar()
        if self.current_page == "Обзор":
            self.show_page("Обзор")
        elif self.current_page == "Стратегии":
            self.show_page("Стратегии")
        elif self.current_page == "Домены":
            self.show_page("Домены")

    def tick(self):
        if self.closing:
            return
        try:
            current = self.is_running()
            if current and not self.last_detected_running and not self.session_started:
                self.session_started = time.time()
            elif not current and self.last_detected_running and self.session_started:
                elapsed = int(time.time() - self.session_started)
                self.stats["last_session_seconds"] = elapsed
                self.stats["total_runtime_seconds"] = self.stats.get("total_runtime_seconds", 0) + elapsed
                self.session_started = None
                self.save_stats()
            self.last_detected_running = current
            self.running = current
            self.metric_values["status"].configure(text="Активно" if current else "Остановлено",
                                                   text_color=GREEN if current else RED)
            self.metric_values["process"].configure(text="Обнаружен" if current else "Не найден")
            self.metric_values["strategy"].configure(text=self.selected_strategy or "Не выбрана")
            self.metric_values["domains"].configure(text=str(len(self.domains)))
            self.metric_values["session"].configure(
                text=self.format_duration(time.time() - self.session_started) if self.session_started else "—"
            )
            self.update_sidebar()
        except Exception:
            logging.exception("UI monitor tick failed")
        self.sample_performance()
        self.after(1000, self.tick)

    def sample_performance(self):
        """Collect system and winws2.exe metrics without blocking the UI."""
        try:
            self.performance_values["system_cpu"] = psutil.cpu_percent(interval=None)
            memory = psutil.virtual_memory()
            self.performance_values["system_ram"] = memory.percent

            processes = self.get_winws_processes()
            if processes:
                process = processes[0]
                try:
                    self.performance_values["process_cpu"] = process.cpu_percent(interval=None)
                    self.performance_values["process_ram"] = process.memory_info().rss / (1024 * 1024)
                    self.performance_values["pid"] = process.pid
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    self.performance_values["process_cpu"] = None
                    self.performance_values["process_ram"] = None
                    self.performance_values["pid"] = None
            else:
                self.performance_values["process_cpu"] = None
                self.performance_values["process_ram"] = None
                self.performance_values["pid"] = None

            self.performance_history["system_cpu"].append(self.performance_values["system_cpu"])
            self.performance_history["system_ram"].append(self.performance_values["system_ram"])
            self.performance_history["process_cpu"].append(
                min(100.0, self.performance_values["process_cpu"])
                if self.performance_values["process_cpu"] is not None else None
            )
            self.performance_history["process_ram"].append(
                self.performance_values["process_ram"]
                if self.performance_values["process_ram"] is not None else None
            )
            self.update_performance_page()
        except Exception:
            logging.exception("Performance sampling failed")

    def update_performance_page(self):
        if self.current_page != "Производительность":
            return
        values = self.performance_values
        display = {
            "system_cpu": f'{values["system_cpu"]:.0f}%',
            "system_ram": f'{values["system_ram"]:.0f}%',
            "process_cpu": f'{values["process_cpu"]:.1f}%' if values["process_cpu"] is not None else "—",
            "process_ram": f'{values["process_ram"]:.1f} MB' if values["process_ram"] is not None else "—",
            "pid": str(values["pid"]) if values["pid"] is not None else "—",
        }
        for key, label in self.performance_value_labels.items():
            label.configure(text=display.get(key, "—"))
        if self.performance_canvas and self.performance_canvas.winfo_exists():
            self.draw_performance_chart()

    def draw_performance_chart(self):
        canvas = self.performance_canvas
        if not canvas or not canvas.winfo_exists():
            return
        canvas.delete("all")
        width = max(canvas.winfo_width(), 400)
        height = max(canvas.winfo_height(), 190)
        left, right, top, bottom = 42, width - 14, 14, height - 26
        plot_h = bottom - top
        plot_w = right - left

        # Grid and scale.
        for pct in (0, 25, 50, 75, 100):
            y = bottom - plot_h * pct / 100
            canvas.create_line(left, y, right, y, fill="#3A3B3F", dash=(2, 4))
            canvas.create_text(left - 8, y, text=str(pct), fill="#96989D",
                               anchor="e", font=("Segoe UI", 9))
        canvas.create_text(left, height - 8, text="60 сек. назад", fill="#96989D",
                           anchor="w", font=("Segoe UI", 8))
        canvas.create_text(right, height - 8, text="сейчас", fill="#96989D",
                           anchor="e", font=("Segoe UI", 8))

        series = [
            ("system_cpu", "#55B8D5"),
            ("system_ram", "#D9B66F"),
            ("process_cpu", "#78B995"),
        ]
        for key, color in series:
            data = list(self.performance_history[key])
            if len(data) < 2:
                continue
            points = []
            start_x = right - plot_w * (len(data) - 1) / 59
            for i, value in enumerate(data):
                if value is None:
                    # A Tkinter line needs at least two coordinate pairs (4 numbers).
                    if len(points) >= 4:
                        canvas.create_line(*points, fill=color, width=2, smooth=True)
                    points = []
                    continue
                x = start_x + plot_w * i / 59
                y = bottom - plot_h * max(0, min(100, value)) / 100
                points.extend((x, y))
            if len(points) >= 4:
                canvas.create_line(*points, fill=color, width=2, smooth=True)

    def page_performance(self):
        self.section_title("Производительность", "Мониторинг системы и процесса winws2.exe · обновление каждую секунду")
        area = ctk.CTkFrame(self.content, fg_color="transparent")
        area.grid(row=1, column=0, sticky="nsew", padx=18, pady=(12, 18))
        area.grid_columnconfigure((0, 1, 2), weight=1)
        area.grid_rowconfigure(2, weight=1)

        cards = [
            ("ЗАГРУЗКА CPU СИСТЕМЫ", "system_cpu"),
            ("ПАМЯТЬ СИСТЕМЫ", "system_ram"),
            ("CPU FLOWSEAL", "process_cpu"),
            ("ПАМЯТЬ FLOWSEAL", "process_ram"),
            ("PID ПРОЦЕССА", "pid"),
        ]
        for index, (title, key) in enumerate(cards):
            card = ctk.CTkFrame(area, fg_color=PANEL, corner_radius=9,
                                border_width=1, border_color=BORDER)
            card.grid(row=index // 3, column=index % 3, sticky="ew", padx=4, pady=4)
            ctk.CTkLabel(card, text=title, text_color=MUTED,
                         font=ctk.CTkFont(size=9, weight="bold")).pack(anchor="w", padx=12, pady=(10, 3))
            value_label = ctk.CTkLabel(card, text="—", text_color=TEXT,
                                       font=ctk.CTkFont(size=19, weight="bold"))
            value_label.pack(anchor="w", padx=12, pady=(0, 10))
            self.performance_value_labels[key] = value_label

        chart_card = ctk.CTkFrame(area, fg_color=PANEL, corner_radius=9,
                                  border_width=1, border_color=BORDER)
        chart_card.grid(row=2, column=0, columnspan=3, sticky="nsew", padx=4, pady=(10, 4))
        ctk.CTkLabel(chart_card, text="Нагрузка за последнюю минуту", text_color=TEXT,
                     font=ctk.CTkFont(size=14, weight="bold")).pack(anchor="w", padx=14, pady=(12, 4))
        legend = ctk.CTkFrame(chart_card, fg_color="transparent")
        legend.pack(anchor="w", padx=14, pady=(0, 4))
        for label, color in [
            ("CPU системы", "#55B8D5"),
            ("Память системы", "#D9B66F"),
            ("CPU winws2.exe", "#78B995"),
        ]:
            ctk.CTkLabel(legend, text=f"● {label}", text_color=color,
                         font=ctk.CTkFont(size=10)).pack(side="left", padx=(0, 18))
        self.performance_canvas = tk.Canvas(
            chart_card, height=250, background=PANEL, highlightthickness=0, bd=0
        )
        self.performance_canvas.pack(fill="both", expand=True, padx=10, pady=(2, 10))
        self.performance_canvas.bind("<Configure>", lambda _event: self.draw_performance_chart())
        ctk.CTkLabel(area,
            text="График показывает проценты от 0 до 100. CPU процесса выше 100% отображается на графике как 100%, но точное значение видно в карточке.",
            text_color=MUTED, wraplength=780, justify="left",
            font=ctk.CTkFont(size=10)).grid(row=3, column=0, columnspan=3, sticky="w", padx=6, pady=6)
        self.update_performance_page()

def main():
    if not restart_as_admin():
        return
    app = FlowsealApp()
    if not validate_flowseal_directory(FLOWSEAL_DIR):
        app.after(
            700,
            lambda: messagebox.showwarning(
                APP_NAME,
                "Папка Flowseal пока не настроена. Открой «Настройки» и выбери "
                "корневую папку Flowseal перед запуском стратегий."
            ),
        )
    app.mainloop()

if __name__ == "__main__":
    main()
