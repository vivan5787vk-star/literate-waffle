from __future__ import annotations

import ast
import html
import importlib
import importlib.util
import io
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ── Auto-install minimal required packages if missing ────────────────────────
_REQUIRED_PKGS = [
    ("telebot", "pyTelegramBotAPI"),
    ("flask", "flask"),
    ("psutil", "psutil"),
]


def _auto_install_missing() -> None:
    missing = []
    for mod, pip_name in _REQUIRED_PKGS:
        try:
            importlib.import_module(mod)
        except ImportError:
            missing.append(pip_name)
    if not missing:
        return
    print(f"[setup] installing missing packages: {', '.join(missing)}", flush=True)
    strategies = [
        [sys.executable, "-m", "pip", "install", "--quiet", *missing],
        [sys.executable, "-m", "pip", "install", "--quiet", "--break-system-packages", *missing],
        [sys.executable, "-m", "pip", "install", "--user", "--quiet", *missing],
    ]
    last_err: Optional[Exception] = None
    for cmd in strategies:
        try:
            subprocess.run(cmd, check=True)
            print("[setup] install ok", flush=True)
            return
        except Exception as exc:
            last_err = exc
    sys.exit(f"[x] auto-install failed: {last_err}. Run: pip install {' '.join(missing)}")


_auto_install_missing()

import psutil
import telebot
from flask import Flask, jsonify
from telebot import types
from telebot.apihelper import ApiTelegramException

# ── Bot API 9.4 Styled Inline Button ─────────────────────────────────────────
class Btn(types.InlineKeyboardButton):
    """InlineKeyboardButton with optional Bot API 9.4 color style."""

    def __init__(self, *args: Any, style: str = "", **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if style:
            self.style = style  # type: ignore[attr-defined]

    def to_dict(self) -> Dict[str, Any]:
        data = super().to_dict()
        if getattr(self, "style", ""):
            data["style"] = self.style
        return data


# ── Configuration ────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent
STORAGE_DIR = BASE_DIR / "storage"
UPLOADS_DIR = STORAGE_DIR / "uploads"
DATA_DIR = STORAGE_DIR / "data"
DB_FILE = DATA_DIR / "panel_db.json"

for _d in (STORAGE_DIR, UPLOADS_DIR, DATA_DIR):
    _d.mkdir(parents=True, exist_ok=True)

BOT_TOKEN_HARDCODED = "BOT_TOKEN"  # ← Yahan apna BotFather token daalein ya env BOT_TOKEN set karein
TOKEN = (
    os.environ.get("BOT_TOKEN")
    or os.environ.get("MAIN_BOT_TOKEN")
    or os.environ.get("TELEGRAM_BOT_TOKEN")
    or BOT_TOKEN_HARDCODED
    or ""
).strip()

try:
    OWNER_ID = int(os.environ.get("OWNER_ID", "8253072984"))
except (TypeError, ValueError):
    OWNER_ID = 0

try:
    KEEPALIVE_PORT = int(os.environ.get("PORT", "10000"))
except (TypeError, ValueError):
    KEEPALIVE_PORT = 10000

BRAND = "ѕιмяαη нoѕтιηg ＲΒOT"
MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
LOG_RING = 200
MAX_LOG_LINES = 45
ENTRY_PY = ("bot.py", "main.py", "app.py", "run.py")
ENTRY_NODE = ("index.js", "bot.js", "main.js", "app.js")
SECRET_ENV_NAMES = {
    "BOT_TOKEN",
    "MAIN_BOT_TOKEN",
    "TELEGRAM_BOT_TOKEN",
    "OWNER_ID",
}
_SKIP_DIR_PARTS = {".deps", ".tmp_run", "__pycache__", "node_modules", ".git", "__MACOSX"}
_PIP_BASE_FLAGS = [
    "--upgrade",
    "--no-input",
    "--no-warn-script-location",
    "--disable-pip-version-check",
]

_PYPI_ALIAS: Dict[str, str] = {
    "telebot": "pyTelegramBotAPI",
    "telegram": "python-telegram-bot",
    "telethon": "Telethon",
    "pyrogram": "Pyrogram",
    "pyromod": "pyromod",
    "tgcrypto": "TgCrypto",
    "PIL": "Pillow",
    "cv2": "opencv-python",
    "bs4": "beautifulsoup4",
    "yaml": "PyYAML",
    "dotenv": "python-dotenv",
    "Crypto": "pycryptodome",
    "Cryptodome": "pycryptodomex",
    "dateutil": "python-dateutil",
    "magic": "python-magic",
    "skimage": "scikit-image",
    "sklearn": "scikit-learn",
    "google": "google-api-python-client",
    "googletrans": "googletrans",
    "OpenSSL": "pyOpenSSL",
    "psycopg2": "psycopg2-binary",
    "MySQLdb": "mysqlclient",
    "serial": "pyserial",
    "ujson": "ujson",
    "uvloop": "uvloop",
    "discord": "discord.py",
    "httpx": "httpx",
    "aiohttp": "aiohttp",
    "aiogram": "aiogram",
    "fastapi": "fastapi",
    "flask": "flask",
    "starlette": "starlette",
    "redis": "redis",
    "pymongo": "pymongo",
    "motor": "motor",
    "psutil": "psutil",
    "schedule": "schedule",
    "apscheduler": "APScheduler",
    "cryptography": "cryptography",
    "github": "PyGithub",
    "requests": "requests",
    "nacl": "PyNaCl",
    "git": "GitPython",
    "jose": "python-jose",
    "pkg_resources": "setuptools",
    "lxml": "lxml",
    "chardet": "chardet",
}

_VALIDATE_SYMBOLS: Dict[str, List[str]] = {
    "telegram": ["Update", "Bot"],
}

# ── Runtime State & Locks ────────────────────────────────────────────────────
_db_lock = threading.RLock()
_runner_lock = threading.RLock()
RUNNING: Dict[str, Dict[str, Any]] = {}
USER_STATES: Dict[int, Dict[str, Any]] = {}
_CRASH_HISTORY: Dict[str, List[float]] = {}

bot: Optional[telebot.TeleBot] = None


# ── Helpers ──────────────────────────────────────────────────────────────────
def esc(val: Any) -> str:
    return html.escape(str(val if val is not None else ""))


def ts_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def fmt_bytes(num: int) -> str:
    val = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if val < 1024 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{num} B"


def fmt_dur(seconds: float) -> str:
    sec = max(0, int(seconds))
    d, rem = divmod(sec, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    parts = []
    if d:
        parts.append(f"{d}d")
    if h:
        parts.append(f"{h}h")
    if m:
        parts.append(f"{m}m")
    if not parts or s:
        parts.append(f"{s}s")
    return " ".join(parts)


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", name or "bot").strip("._")
    return cleaned[:48] or "bot"


def is_owner(uid: int) -> bool:
    return OWNER_ID > 0 and int(uid) == int(OWNER_ID)


# ── JSON Database (Thread-Safe + Atomic) ─────────────────────────────────────
def _default_db() -> Dict[str, Any]:
    return {"settings": {}, "users": {}, "bots": {}}


def db_load() -> Dict[str, Any]:
    with _db_lock:
        if not DB_FILE.exists():
            return _default_db()
        try:
            data = json.loads(DB_FILE.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return _default_db()
            data.setdefault("settings", {})
            data.setdefault("users", {})
            data.setdefault("bots", {})
            return data
        except Exception:
            return _default_db()


def db_save(data: Dict[str, Any]) -> None:
    with _db_lock:
        tmp = DB_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, DB_FILE)


def get_user(uid: int) -> Optional[Dict[str, Any]]:
    return db_load()["users"].get(str(uid))


def save_user(user_doc: Dict[str, Any]) -> None:
    with _db_lock:
        d = db_load()
        d["users"][str(user_doc["id"])] = user_doc
        db_save(d)


def find_bot(bot_id: str) -> Optional[Dict[str, Any]]:
    return db_load()["bots"].get(bot_id)


def save_bot(bot_doc: Dict[str, Any]) -> None:
    with _db_lock:
        d = db_load()
        d["bots"][bot_doc["id"]] = bot_doc
        db_save(d)


def delete_bot_record(bot_id: str) -> None:
    with _db_lock:
        d = db_load()
        d["bots"].pop(bot_id, None)
        db_save(d)


def list_user_bots(uid: int) -> List[Dict[str, Any]]:
    bots = [b for b in db_load()["bots"].values() if int(b.get("owner", 0)) == int(uid)]
    return sorted(bots, key=lambda x: x.get("created_at", ""), reverse=True)


def list_all_bots() -> List[Dict[str, Any]]:
    return sorted(db_load()["bots"].values(), key=lambda x: x.get("created_at", ""), reverse=True)


def user_bot_limit(uid: int) -> Optional[int]:
    """None means unlimited (Owner). Approved normal users get strictly 1 bot."""
    if is_owner(uid):
        return None
    u = get_user(uid)
    if not u or u.get("status") != "approved":
        return 0
    return int(u.get("bot_limit", 1))


def is_user_authorized(uid: int) -> bool:
    if is_owner(uid):
        return True
    u = get_user(uid)
    return bool(u and u.get("status") == "approved")


# ── Safe Telegram Messaging ──────────────────────────────────────────────────
def safe_edit(
    chat_id: int,
    msg_id: int,
    text: str,
    reply_markup: Optional[types.InlineKeyboardMarkup] = None,
) -> None:
    assert bot is not None
    try:
        bot.edit_message_text(
            text,
            chat_id=chat_id,
            message_id=msg_id,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except ApiTelegramException as exc:
        if "message is not modified" in str(exc).lower():
            return
        try:
            bot.send_message(
                chat_id,
                text,
                parse_mode="HTML",
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )
        except Exception:
            pass
    except Exception:
        pass


def safe_send(
    chat_id: int,
    text: str,
    reply_markup: Optional[types.InlineKeyboardMarkup] = None,
) -> Optional[types.Message]:
    assert bot is not None
    try:
        return bot.send_message(
            chat_id,
            text,
            parse_mode="HTML",
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except Exception:
        return None


def safe_answer(call_id: str, text: str = "", show_alert: bool = False) -> None:
    assert bot is not None
    try:
        bot.answer_callback_query(call_id, text=text, show_alert=show_alert)
    except Exception:
        pass


# ── Flask Keep-Alive Server ──────────────────────────────────────────────────
_ka_app = Flask("hosting_keepalive")


@_ka_app.route("/")
def _ka_root():
    return jsonify({"status": "ok", "brand": BRAND, "running_bots": len(RUNNING)})


@_ka_app.route("/health")
def _ka_health():
    return "ok", 200


def _start_keepalive() -> None:
    import logging

    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    def _run() -> None:
        try:
            _ka_app.run(host="0.0.0.0", port=KEEPALIVE_PORT, threaded=True, use_reloader=False)
        except Exception as exc:
            print(f"[keepalive] error: {exc}", flush=True)

    threading.Thread(target=_run, daemon=True, name="keepalive").start()


# ── Bot Process & Dependency Engine ──────────────────────────────────────────
def _iter_user_files(bot_dir: Path, suffix: str) -> List[Path]:
    out = [
        p
        for p in bot_dir.rglob(f"*{suffix}")
        if p.is_file() and not any(part in _SKIP_DIR_PARTS for part in p.parts)
    ]
    return sorted(out, key=lambda x: (len(x.parts), str(x)))


def detect_entry(bot_dir: Path) -> Tuple[Optional[str], Optional[str]]:
    """Detect Python or Node entry file (supports nested folder inside ZIP)."""
    for name in ENTRY_PY:
        if (bot_dir / name).is_file():
            return ("python", name)
    for name in ENTRY_NODE:
        if (bot_dir / name).is_file():
            return ("node", name)

    py_files = _iter_user_files(bot_dir, ".py")
    for name in ENTRY_PY:
        for p in py_files:
            if p.name == name:
                return ("python", str(p.relative_to(bot_dir)))

    js_files = _iter_user_files(bot_dir, ".js")
    for name in ENTRY_NODE:
        for p in js_files:
            if p.name == name:
                return ("node", str(p.relative_to(bot_dir)))

    if py_files:
        return ("python", str(py_files[0].relative_to(bot_dir)))
    if js_files:
        return ("node", str(js_files[0].relative_to(bot_dir)))
    return (None, None)


def _purge_bad_install(deps_dir: Path, mod_name: str) -> None:
    if not deps_dir.exists():
        return
    target = deps_dir / mod_name
    if target.exists():
        shutil.rmtree(str(target), ignore_errors=True)
    for child in list(deps_dir.iterdir()):
        lower = child.name.lower()
        if lower.endswith((".dist-info", ".egg-info")) and lower.startswith(mod_name.lower()):
            if child.is_dir():
                shutil.rmtree(str(child), ignore_errors=True)
            else:
                try:
                    child.unlink()
                except Exception:
                    pass


def _scan_imports(bot_dir: Path) -> List[str]:
    found = set()
    for pyfile in _iter_user_files(bot_dir, ".py"):
        try:
            tree = ast.parse(pyfile.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name:
                        found.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    continue
                if node.module:
                    found.add(node.module.split(".")[0])
    return sorted(found)


def _filter_third_party(modules: List[str], bot_dir: Path) -> List[str]:
    stdlib = set(getattr(sys, "stdlib_module_names", set()))
    skip = stdlib | {"__future__", ""}
    deps_dir = bot_dir / ".deps"

    for p in _iter_user_files(bot_dir, ".py"):
        skip.add(p.stem)
        if p.parent != bot_dir and (p.parent / "__init__.py").exists():
            skip.add(p.parent.name)

    deps_str = str(deps_dir)
    added_path = False
    if deps_dir.exists() and deps_str not in sys.path:
        sys.path.insert(0, deps_str)
        added_path = True

    out: List[str] = []
    seen = set()
    try:
        for mod in modules:
            if not mod or mod in skip:
                continue
            try:
                if importlib.util.find_spec(mod) is not None:
                    needed = _VALIDATE_SYMBOLS.get(mod)
                    if needed:
                        try:
                            loaded = importlib.import_module(mod)
                            if all(hasattr(loaded, sym) for sym in needed):
                                continue
                        except Exception:
                            pass
                        sys.modules.pop(mod, None)
                        _purge_bad_install(deps_dir, mod)
                    else:
                        continue
            except (ImportError, ValueError):
                pass
            pip_name = _PYPI_ALIAS.get(mod, mod)
            if pip_name not in seen:
                seen.add(pip_name)
                out.append(pip_name)
    finally:
        if added_path:
            try:
                sys.path.remove(deps_str)
            except ValueError:
                pass
    return out


def _pip_env() -> Dict[str, str]:
    env = {
        **os.environ,
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
        "PIP_ROOT_USER_ACTION": "ignore",
    }
    env.pop("PYTHONUSERBASE", None)
    env.pop("PIP_USER", None)
    return env


def safe_env(bot_dir: Path, extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in SECRET_ENV_NAMES}
    tmp_dir = bot_dir / ".tmp_run"
    deps_dir = bot_dir / ".deps"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    deps_dir.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(bot_dir)
    env["TMPDIR"] = str(tmp_dir)
    env.setdefault("NODE_ENV", "production")
    existing_pp = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = f"{deps_dir}:{existing_pp}" if existing_pp else str(deps_dir)
    if extra:
        for k, v in extra.items():
            if k not in SECRET_ENV_NAMES:
                env[str(k)] = str(v)
    return env


def install_deps(bot_dir: Path, kind: str, log: List[str]) -> None:
    try:
        if kind == "python":
            deps_dir = bot_dir / ".deps"
            deps_dir.mkdir(parents=True, exist_ok=True)
            pip_env = _pip_env()

            req_candidates = [bot_dir / "requirements.txt"] + [
                p
                for p in bot_dir.rglob("requirements.txt")
                if not any(part in _SKIP_DIR_PARTS for part in p.parts)
            ]
            req = next((p for p in req_candidates if p.is_file()), None)
            if req:
                log.append("--- Installing requirements.txt ---")
                res = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "--target", str(deps_dir), *_PIP_BASE_FLAGS, "-r", str(req)],
                    cwd=str(bot_dir),
                    timeout=300,
                    capture_output=True,
                    text=True,
                    env=pip_env,
                )
                for ln in (res.stdout or "").splitlines()[-10:]:
                    log.append(ln)
                for ln in (res.stderr or "").splitlines()[-8:]:
                    log.append(ln)
                log.append(f"[ok] requirements.txt finished (rc={res.returncode})")

            modules = _scan_imports(bot_dir)
            third_party = _filter_third_party(modules, bot_dir)
            if third_party:
                log.append(f"--- Auto-installing: {', '.join(third_party)} ---")
                res2 = subprocess.run(
                    [sys.executable, "-m", "pip", "install", "--target", str(deps_dir), *_PIP_BASE_FLAGS, *third_party],
                    cwd=str(bot_dir),
                    timeout=300,
                    capture_output=True,
                    text=True,
                    env=pip_env,
                )
                for ln in (res2.stdout or "").splitlines()[-10:]:
                    log.append(ln)
                for ln in (res2.stderr or "").splitlines()[-8:]:
                    log.append(ln)
                log.append(f"[ok] auto-install finished (rc={res2.returncode})")

        elif kind == "node":
            pkg = bot_dir / "package.json"
            if pkg.is_file() and not (bot_dir / "node_modules").exists():
                log.append("--- Running npm install ---")
                res = subprocess.run(
                    ["npm", "install", "--omit=dev", "--no-audit", "--no-fund"],
                    cwd=str(bot_dir),
                    timeout=240,
                    capture_output=True,
                    text=True,
                )
                for ln in (res.stdout or "").splitlines()[-10:]:
                    log.append(ln)
                for ln in (res.stderr or "").splitlines()[-8:]:
                    log.append(ln)
                log.append(f"[ok] npm install finished (rc={res.returncode})")
    except subprocess.TimeoutExpired:
        log.append("[warn] dependency install timed out")
    except Exception as exc:
        log.append(f"[warn] dependency install error: {exc}")


def _drain_proc(bot_id: str, proc: subprocess.Popen, log: List[str]) -> None:
    try:
        if proc.stdout:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", "replace").rstrip()
                log.append(line)
                if len(log) > LOG_RING:
                    del log[: len(log) - LOG_RING]
    except Exception:
        pass

    try:
        rc = proc.wait()
        log.append(f"--- Process exited (rc={rc}) ---")
        with _runner_lock:
            info = RUNNING.get(bot_id)
            was_manual = (info is None) or bool(info.get("manual_stop"))
            if info and info.get("proc") is proc:
                RUNNING.pop(bot_id, None)

        b_doc = find_bot(bot_id)
        if not b_doc:
            return

        tail = [ln for ln in log[-12:] if ln and not ln.startswith("---")]
        b_doc["last_error"] = "\n".join(tail[-6:])[:1200] if rc not in (0, None) else ""
        b_doc["last_exit_code"] = rc
        b_doc["last_exit_at"] = ts_iso()
        b_doc["status"] = "stopped" if was_manual else ("crashed" if rc not in (0, None) else "stopped")
        save_bot(b_doc)

        # Auto-restart on crash (max 5 crashes in 5 minutes)
        if not was_manual and rc not in (0, None):
            now = time.time()
            hist = [t for t in _CRASH_HISTORY.get(bot_id, []) if now - t < 300]
            hist.append(now)
            _CRASH_HISTORY[bot_id] = hist
            if len(hist) <= 5:
                log.append(f"[auto-restart] restarting in 3s ({len(hist)}/5)...")
                time.sleep(3)
                fresh = find_bot(bot_id)
                if fresh and fresh.get("status") != "stopped":
                    start_child(fresh, skip_deps=True)
            else:
                log.append("[auto-restart] paused after 5 crashes in 5 min.")
    except Exception:
        pass


def start_child(bot_doc: Dict[str, Any], skip_deps: bool = False) -> Dict[str, Any]:
    bid = bot_doc["id"]
    with _runner_lock:
        existing = RUNNING.get(bid)
        if existing and existing["proc"].poll() is None:
            return {"ok": False, "error": "Bot is already running."}

    bot_dir = Path(bot_doc["dir"])
    if not bot_dir.exists():
        return {"ok": False, "error": "Bot directory not found."}

    kind, entry = detect_entry(bot_dir)
    if not kind or not entry:
        return {"ok": False, "error": "No .py or .js entry file found."}

    log: List[str] = [f"=== START {ts_iso()} ({kind}: {entry}) ==="]
    if not skip_deps:
        install_deps(bot_dir, kind, log)

    entry_path = bot_dir / entry
    run_cwd = entry_path.parent
    cmd = ["node", entry_path.name] if kind == "node" else [sys.executable, "-u", entry_path.name]

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(run_cwd),
            env=safe_env(bot_dir, bot_doc.get("env") or {}),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            preexec_fn=os.setsid if os.name == "posix" else None,
        )
    except Exception as exc:
        return {"ok": False, "error": f"Failed to start process: {exc}"}

    info = {
        "proc": proc,
        "kind": kind,
        "entry": entry,
        "started": time.time(),
        "log": log,
        "manual_stop": False,
    }
    with _runner_lock:
        RUNNING[bid] = info

    threading.Thread(target=_drain_proc, args=(bid, proc, log), daemon=True).start()

    bot_doc["kind"] = kind
    bot_doc["entry"] = entry
    bot_doc["status"] = "running"
    bot_doc["last_started"] = ts_iso()
    bot_doc["last_error"] = ""
    save_bot(bot_doc)
    return {"ok": True, "pid": proc.pid, "kind": kind, "entry": entry}


def stop_child(bot_id: str, manual: bool = True) -> Dict[str, Any]:
    with _runner_lock:
        info = RUNNING.get(bot_id)

    if info:
        info["manual_stop"] = manual
        proc: subprocess.Popen = info["proc"]
        pids = []
        try:
            parent = psutil.Process(proc.pid)
            pids = [c.pid for c in parent.children(recursive=True)]
        except Exception:
            pass

        try:
            if os.name == "posix":
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            else:
                proc.terminate()
        except Exception:
            pass

        try:
            proc.wait(timeout=4)
        except Exception:
            try:
                if os.name == "posix":
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                else:
                    proc.kill()
            except Exception:
                pass

        for cpid in pids:
            try:
                psutil.Process(cpid).kill()
            except Exception:
                pass

        with _runner_lock:
            RUNNING.pop(bot_id, None)

    b_doc = find_bot(bot_id)
    if b_doc:
        b_doc["status"] = "stopped"
        save_bot(b_doc)
    return {"ok": True}


def restart_child(bot_doc: Dict[str, Any]) -> Dict[str, Any]:
    stop_child(bot_doc["id"], manual=True)
    time.sleep(0.5)
    return start_child(bot_doc, skip_deps=False)


def is_bot_running(bot_id: str) -> bool:
    with _runner_lock:
        info = RUNNING.get(bot_id)
        return bool(info and info["proc"].poll() is None)


def get_bot_runtime_stats(bot_id: str) -> Dict[str, Any]:
    with _runner_lock:
        info = RUNNING.get(bot_id)
        if not info or info["proc"].poll() is not None:
            return {"running": False}
        pid = info["proc"].pid
        uptime = time.time() - info["started"]
    mem_mb = 0.0
    try:
        p = psutil.Process(pid)
        mem_mb = p.memory_info().rss / (1024 * 1024)
    except Exception:
        pass
    return {"running": True, "pid": pid, "uptime": uptime, "mem_mb": mem_mb}


def safe_extract_zip(zip_bytes: bytes, dest_dir: Path) -> None:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        dest_resolved = dest_dir.resolve()
        for member in zf.infolist():
            if member.is_dir():
                continue
            parts = Path(member.filename).parts
            if any(p in ("..", "") or p.startswith("/") for p in parts):
                continue
            if "__MACOSX" in parts:
                continue
            target = (dest_dir / member.filename).resolve()
            if not str(target).startswith(str(dest_resolved)):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member, "r") as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)


# ── Keyboards ────────────────────────────────────────────────────────────────
def main_menu_kb(uid: int) -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup(row_width=2)
    bots_count = len(list_user_bots(uid))
    limit = user_bot_limit(uid)
    limit_txt = "∞" if limit is None else str(limit)

    kb.add(
        Btn(f"🤖 My Bots ({bots_count}/{limit_txt})", callback_data="menu_bots", style="primary"),
        Btn("📤 Upload Bot", callback_data="menu_upload", style="success"),
    )
    if is_owner(uid):
        pending_cnt = sum(1 for u in db_load()["users"].values() if u.get("status") == "pending")
        badge = f" ({pending_cnt})" if pending_cnt else ""
        kb.add(
            Btn(f"👑 Admin Panel{badge}", callback_data="menu_admin", style="danger"),
            Btn("📊 Server Status", callback_data="admin_server", style="primary"),
        )
    else:
        kb.add(
            Btn("👤 My Account", callback_data="menu_account", style="primary"),
            Btn("❓ Help", callback_data="menu_help", style="primary"),
        )
    if is_owner(uid):
        kb.add(Btn("❓ Help", callback_data="menu_help", style="primary"))
    return kb


def back_main_kb() -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup().add(
        Btn("⬅️ Main Menu", callback_data="menu_main", style="primary")
    )


def cancel_kb(back_cb: str = "menu_main") -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup().add(
        Btn("❌ Cancel", callback_data=f"cancel_state:{back_cb}", style="danger")
    )


def bot_actions_kb(bot_id: str, running: bool, back_cb: str = "menu_bots") -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup(row_width=2)
    if running:
        kb.add(
            Btn("⏹ Stop", callback_data=f"bot_stop:{bot_id}", style="danger"),
            Btn("🔄 Restart", callback_data=f"bot_restart:{bot_id}", style="success"),
        )
    else:
        kb.add(
            Btn("▶️ Start", callback_data=f"bot_start:{bot_id}", style="success"),
            Btn("🔄 Restart", callback_data=f"bot_restart:{bot_id}", style="primary"),
        )
    kb.add(
        Btn("📜 Live Logs", callback_data=f"bot_logs:{bot_id}", style="primary"),
        Btn("⚙️ Env Vars", callback_data=f"bot_env:{bot_id}", style="primary"),
    )
    kb.add(
        Btn("📦 Install Pkg", callback_data=f"bot_pip:{bot_id}", style="primary"),
        Btn("📥 Download ZIP", callback_data=f"bot_dl:{bot_id}", style="primary"),
    )
    kb.add(Btn("🗑 Delete Bot", callback_data=f"bot_del_ask:{bot_id}", style="danger"))
    kb.add(Btn("⬅️ Back", callback_data=back_cb, style="primary"))
    return kb


def admin_kb() -> types.InlineKeyboardMarkup:
    users = db_load()["users"].values()
    pending_cnt = sum(1 for u in users if u.get("status") == "pending")
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        Btn(f"⏳ Pending ({pending_cnt})", callback_data="admin_pending", style="danger" if pending_cnt else "primary"),
        Btn("👥 Users", callback_data="admin_users", style="primary"),
    )
    kb.add(
        Btn("🤖 All Bots", callback_data="admin_bots", style="primary"),
        Btn("📊 Server Status", callback_data="admin_server", style="primary"),
    )
    kb.add(Btn("📢 Broadcast", callback_data="admin_broadcast", style="primary"))
    kb.add(Btn("⬅️ Main Menu", callback_data="menu_main", style="primary"))
    return kb


# ── Views / Renderers ────────────────────────────────────────────────────────
def render_main_menu(uid: int) -> Tuple[str, types.InlineKeyboardMarkup]:
    bots = list_user_bots(uid)
    running_cnt = sum(1 for b in bots if is_bot_running(b["id"]))
    if is_owner(uid):
        role_line = "👑 <b>Role:</b> Owner (Unlimited Bots)"
        limit_line = f"🤖 <b>Your Bots:</b> <code>{len(bots)} / Unlimited</code> ({running_cnt} running)"
    else:
        lim = user_bot_limit(uid) or 1
        role_line = "✅ <b>Role:</b> Approved User"
        limit_line = f"🤖 <b>Bot Limit:</b> <code>{len(bots)} / {lim}</code> ({running_cnt} running)"

    text = (
        f"<b>🚀 {esc(BRAND)}</b>\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"{role_line}\n"
        f"{limit_line}\n\n"
        f"<blockquote>Upload Python (.py), Node.js (.js), or .zip bots with auto dependency install and live logs.</blockquote>"
    )
    return text, main_menu_kb(uid)


def render_bots_list(uid: int) -> Tuple[str, types.InlineKeyboardMarkup]:
    bots = list_user_bots(uid)
    kb = types.InlineKeyboardMarkup(row_width=1)
    if not bots:
        text = (
            "<b>🤖 My Bots</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            "You haven't uploaded any bots yet.\n"
            "Tap <b>📤 Upload Bot</b> to deploy your first bot."
        )
        kb.add(Btn("📤 Upload Bot", callback_data="menu_upload", style="success"))
        kb.add(Btn("⬅️ Main Menu", callback_data="menu_main", style="primary"))
        return text, kb

    lines = ["<b>🤖 My Bots</b>", "━━━━━━━━━━━━━━━━"]
    for b in bots:
        run = is_bot_running(b["id"])
        icon = "🟢" if run else ("⚠️" if b.get("status") == "crashed" else "🔴")
        lines.append(f"{icon} <b>{esc(b['name'])}</b> — <code>{esc(b.get('kind', '?'))}</code>")
        kb.add(Btn(f"{icon} {b['name']}", callback_data=f"bot_view:{b['id']}", style="primary"))

    kb.add(Btn("📤 Upload Bot", callback_data="menu_upload", style="success"))
    kb.add(Btn("⬅️ Main Menu", callback_data="menu_main", style="primary"))
    return "\n".join(lines), kb


def render_bot_view(bot_id: str, back_cb: str = "menu_bots") -> Tuple[str, types.InlineKeyboardMarkup]:
    b = find_bot(bot_id)
    if not b:
        return "❌ Bot not found.", back_main_kb()

    rt = get_bot_runtime_stats(bot_id)
    running = rt.get("running", False)
    status_str = "🟢 Running" if running else ("⚠️ Crashed" if b.get("status") == "crashed" else "🔴 Stopped")
    env_count = len(b.get("env") or {})

    lines = [
        f"<b>🤖 {esc(b['name'])}</b>",
        "━━━━━━━━━━━━━━━━",
        f"• <b>ID:</b> <code>{esc(b['id'])}</code>",
        f"• <b>Status:</b> {status_str}",
        f"• <b>Runtime:</b> <code>{esc(b.get('kind', 'unknown'))}</code> (<code>{esc(b.get('entry', '?'))}</code>)",
        f"• <b>Env Vars:</b> <code>{env_count}</code>",
    ]
    if running:
        lines.append(f"• <b>PID:</b> <code>{rt['pid']}</code> | <b>RAM:</b> <code>{rt['mem_mb']:.1f} MB</code>")
        lines.append(f"• <b>Uptime:</b> <code>{fmt_dur(rt['uptime'])}</code>")
    elif b.get("last_error"):
        lines.append(f"\n<b>Last Error:</b>\n<pre>{esc(b['last_error'][-700:])}</pre>")

    return "\n".join(lines), bot_actions_kb(bot_id, running, back_cb=back_cb)


def render_help(uid: int) -> Tuple[str, types.InlineKeyboardMarkup]:
    limit_note = "Unlimited bots (Owner)" if is_owner(uid) else "1 bot per approved user"
    text = (
        "<b>❓ How To Use</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        "1. Tap <b>📤 Upload Bot</b> and send a <code>.py</code>, <code>.js</code>, or <code>.zip</code> file.\n"
        "2. Dependencies from <code>requirements.txt</code> / imports (or <code>package.json</code>) are installed automatically.\n"
        "3. Use <b>⚙️ Env Vars</b> to add tokens/keys (e.g. <code>BOT_TOKEN=123:abc</code>).\n"
        "4. Use <b>📜 Live Logs</b> to inspect output or errors.\n\n"
        f"<b>Hosting Limit:</b> {limit_note}"
    )
    return text, back_main_kb()


def render_admin_panel() -> Tuple[str, types.InlineKeyboardMarkup]:
    d = db_load()
    users = list(d["users"].values())
    approved = sum(1 for u in users if u.get("status") == "approved")
    pending = sum(1 for u in users if u.get("status") == "pending")
    rejected = sum(1 for u in users if u.get("status") == "rejected")
    banned = sum(1 for u in users if u.get("status") == "banned")
    total_bots = len(d["bots"])
    running_bots = sum(1 for bid in d["bots"] if is_bot_running(bid))

    text = (
        "<b>👑 Admin Panel</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        f"• <b>Approved Users:</b> <code>{approved}</code>\n"
        f"• <b>Pending Requests:</b> <code>{pending}</code>\n"
        f"• <b>Rejected / Banned:</b> <code>{rejected} / {banned}</code>\n"
        f"• <b>Total Bots:</b> <code>{total_bots}</code> (<code>{running_bots}</code> running)"
    )
    return text, admin_kb()


def render_server_status() -> Tuple[str, types.InlineKeyboardMarkup]:
    cpu = psutil.cpu_percent(interval=0.2)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(str(BASE_DIR))
    running_cnt = sum(1 for bid in list(RUNNING.keys()) if is_bot_running(bid))
    total_bots = len(db_load()["bots"])

    text = (
        "<b>📊 Server Status</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        f"• <b>CPU Usage:</b> <code>{cpu:.1f}%</code>\n"
        f"• <b>RAM Usage:</b> <code>{mem.percent:.1f}%</code> ({fmt_bytes(mem.used)} / {fmt_bytes(mem.total)})\n"
        f"• <b>Disk Usage:</b> <code>{disk.percent:.1f}%</code> ({fmt_bytes(disk.used)} / {fmt_bytes(disk.total)})\n"
        f"• <b>Running Bots:</b> <code>{running_cnt} / {total_bots}</code>"
    )
    kb = types.InlineKeyboardMarkup()
    kb.add(Btn("🔄 Refresh", callback_data="admin_server", style="success"))
    kb.add(Btn("⬅️ Admin Panel", callback_data="menu_admin", style="primary"))
    return text, kb


# ── Owner Approval Notification ──────────────────────────────────────────────
def send_owner_approval_request(tg_user: types.User) -> None:
    if OWNER_ID <= 0:
        return
    full_name = " ".join(x for x in (tg_user.first_name, tg_user.last_name) if x).strip() or "Unknown"
    uname = f"@{tg_user.username}" if tg_user.username else "None"
    text = (
        "<b>🔔 New User Access Request</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        f"• <b>User ID:</b> <code>{tg_user.id}</code>\n"
        f"• <b>Name:</b> {esc(full_name)}\n"
        f"• <b>Username:</b> {esc(uname)}\n"
        f"• <b>Profile:</b> <a href=\"tg://user?id={tg_user.id}\">Open Profile</a>\n"
        f"• <b>Time:</b> <code>{ts_iso()}</code>\n\n"
        "<blockquote>Confirm karne par is user ko <b>1 Bot</b> host karne ki permission milegi.</blockquote>"
    )
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        Btn("✅ Confirm (1 Bot)", callback_data=f"uauth_ok:{tg_user.id}", style="success"),
        Btn("❌ Reject", callback_data=f"uauth_no:{tg_user.id}", style="danger"),
    )
    safe_send(OWNER_ID, text, reply_markup=kb)


def ensure_user_access_on_start(message: types.Message) -> bool:
    """Handle /start access control. Returns True if authorized to open menu."""
    global OWNER_ID
    tg_user = message.from_user
    if not tg_user:
        return False
    uid = tg_user.id

    # Auto-claim owner if OWNER_ID wasn't configured
    if OWNER_ID <= 0:
        d = db_load()
        saved_owner = int(d["settings"].get("owner_id", 0) or 0)
        if saved_owner > 0:
            OWNER_ID = saved_owner
        else:
            OWNER_ID = uid
            d["settings"]["owner_id"] = uid
            db_save(d)

    full_name = " ".join(x for x in (tg_user.first_name, tg_user.last_name) if x).strip() or "Unknown"
    username = tg_user.username or ""

    if is_owner(uid):
        u = get_user(uid) or {"id": uid, "created_at": ts_iso()}
        u.update({"name": full_name, "username": username, "status": "approved", "bot_limit": 0})
        save_user(u)
        return True

    u = get_user(uid)
    if u is None:
        u = {
            "id": uid,
            "name": full_name,
            "username": username,
            "status": "pending",
            "bot_limit": 0,
            "created_at": ts_iso(),
        }
        save_user(u)
        send_owner_approval_request(tg_user)
        safe_send(
            message.chat.id,
            "<b>⏳ Access Request Sent</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            "Aapki request owner ke paas bhej di gayi hai.\n"
            "Owner confirm karne ke baad aapko <b>1 bot</b> host karne ka access mil jayega.",
        )
        return False

    # Update name/username silently
    u["name"] = full_name
    u["username"] = username
    save_user(u)

    status = u.get("status", "pending")
    if status == "approved":
        return True
    if status == "pending":
        safe_send(
            message.chat.id,
            "<b>⏳ Approval Pending</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            "Aapki request abhi owner ke paas pending hai. Confirm hone par aapko notification mil jayega.",
        )
        return False
    if status == "rejected":
        safe_send(
            message.chat.id,
            "<b>❌ Access Rejected</b>\n"
            "━━━━━━━━━━━━━━━━\n"
            "Owner ne aapki access request reject kar di hai.",
        )
        return False
    safe_send(
        message.chat.id,
        "<b>🚫 Account Banned</b>\n"
        "━━━━━━━━━━━━━━━━\n"
        "Aapko is bot se ban kar diya gaya hai.",
    )
    return False


# ── Handlers Registration ────────────────────────────────────────────────────
def register_handlers(b: telebot.TeleBot) -> None:
    @b.message_handler(commands=["start", "menu"])
    def cmd_start(message: types.Message) -> None:
        if message.chat.type != "private" or not message.from_user:
            return
        USER_STATES.pop(message.from_user.id, None)
        if not ensure_user_access_on_start(message):
            return
        text, kb = render_main_menu(message.from_user.id)
        safe_send(message.chat.id, text, reply_markup=kb)

    @b.message_handler(commands=["help"])
    def cmd_help(message: types.Message) -> None:
        if message.chat.type != "private" or not message.from_user:
            return
        if not is_user_authorized(message.from_user.id):
            ensure_user_access_on_start(message)
            return
        text, kb = render_help(message.from_user.id)
        safe_send(message.chat.id, text, reply_markup=kb)

    @b.message_handler(commands=["id"])
    def cmd_id(message: types.Message) -> None:
        if message.chat.type != "private" or not message.from_user:
            return
        safe_send(message.chat.id, f"🆔 Your User ID: <code>{message.from_user.id}</code>")

    @b.message_handler(commands=["cancel"])
    def cmd_cancel(message: types.Message) -> None:
        if message.chat.type != "private" or not message.from_user:
            return
        USER_STATES.pop(message.from_user.id, None)
        if not is_user_authorized(message.from_user.id):
            return
        text, kb = render_main_menu(message.from_user.id)
        safe_send(message.chat.id, text, reply_markup=kb)

    @b.message_handler(commands=["admin"])
    def cmd_admin(message: types.Message) -> None:
        if message.chat.type != "private" or not message.from_user:
            return
        uid = message.from_user.id
        if not is_owner(uid):
            # Strict stealth mode for non-owners
            if is_user_authorized(uid):
                text, kb = render_main_menu(uid)
                safe_send(message.chat.id, text, reply_markup=kb)
            return
        text, kb = render_admin_panel()
        safe_send(message.chat.id, text, reply_markup=kb)

    @b.callback_query_handler(func=lambda c: True)
    def on_callback(call: types.CallbackQuery) -> None:
        if not call.from_user or not call.message:
            return
        uid = call.from_user.id
        chat_id = call.message.chat.id
        msg_id = call.message.message_id
        data = call.data or ""

        # ── Owner Approval Actions (Confirm / Reject) ────────────────────
        if data.startswith(("uauth_ok:", "uauth_no:")):
            if not is_owner(uid):
                safe_answer(call.id, "Unauthorized.", show_alert=True)
                return
            action, target_str = data.split(":", 1)
            target_uid = int(target_str)
            u = get_user(target_uid)
            if not u:
                safe_answer(call.id, "User not found.", show_alert=True)
                return

            uname = f"@{u['username']}" if u.get("username") else "None"
            if action == "uauth_ok":
                u["status"] = "approved"
                u["bot_limit"] = 1
                u["approved_at"] = ts_iso()
                save_user(u)
                safe_answer(call.id, "✅ User approved (1 Bot limit)")
                safe_edit(
                    chat_id,
                    msg_id,
                    f"<b>✅ User Approved (1 Bot Limit)</b>\n"
                    f"━━━━━━━━━━━━━━━━\n"
                    f"• <b>User ID:</b> <code>{target_uid}</code>\n"
                    f"• <b>Name:</b> {esc(u.get('name', 'Unknown'))}\n"
                    f"• <b>Username:</b> {esc(uname)}\n"
                    f"• <b>Limit:</b> <code>1 Bot</code>",
                )
                kb_user = types.InlineKeyboardMarkup().add(
                    Btn("🚀 Open Main Menu", callback_data="menu_main", style="success")
                )
                safe_send(
                    target_uid,
                    "<b>✅ Access Approved!</b>\n"
                    "━━━━━━━━━━━━━━━━\n"
                    "Owner ne aapki request confirm kar di hai.\n"
                    "Ab aap <b>1 bot</b> host kar sakte hain.",
                    reply_markup=kb_user,
                )
            else:
                u["status"] = "rejected"
                u["bot_limit"] = 0
                u["rejected_at"] = ts_iso()
                save_user(u)
                safe_answer(call.id, "❌ User rejected")
                safe_edit(
                    chat_id,
                    msg_id,
                    f"<b>❌ User Rejected</b>\n"
                    f"━━━━━━━━━━━━━━━━\n"
                    f"• <b>User ID:</b> <code>{target_uid}</code>\n"
                    f"• <b>Name:</b> {esc(u.get('name', 'Unknown'))}\n"
                    f"• <b>Username:</b> {esc(uname)}",
                )
                safe_send(
                    target_uid,
                    "<b>❌ Access Rejected</b>\n"
                    "━━━━━━━━━━━━━━━━\n"
                    "Owner ne aapki access request reject kar di hai.",
                )
            return

        # ── Authorization Gate for All Other Callbacks ───────────────────
        if not is_user_authorized(uid):
            safe_answer(call.id, "Access not approved yet.", show_alert=True)
            return

        # ── Cancel FSM State ─────────────────────────────────────────────
        if data.startswith("cancel_state:"):
            USER_STATES.pop(uid, None)
            target = data.split(":", 1)[1]
            safe_answer(call.id, "Cancelled")
            if target.startswith("bot_view:"):
                bid = target.split(":", 1)[1]
                text, kb = render_bot_view(bid)
                safe_edit(chat_id, msg_id, text, kb)
            elif target == "menu_admin" and is_owner(uid):
                text, kb = render_admin_panel()
                safe_edit(chat_id, msg_id, text, kb)
            else:
                text, kb = render_main_menu(uid)
                safe_edit(chat_id, msg_id, text, kb)
            return

        # ── Core Menus ───────────────────────────────────────────────────
        if data == "menu_main":
            USER_STATES.pop(uid, None)
            safe_answer(call.id)
            text, kb = render_main_menu(uid)
            safe_edit(chat_id, msg_id, text, kb)
            return

        if data == "menu_bots":
            USER_STATES.pop(uid, None)
            safe_answer(call.id)
            text, kb = render_bots_list(uid)
            safe_edit(chat_id, msg_id, text, kb)
            return

        if data == "menu_account":
            safe_answer(call.id)
            bots = list_user_bots(uid)
            lim = user_bot_limit(uid)
            lim_str = "Unlimited" if lim is None else str(lim)
            text = (
                "<b>👤 My Account</b>\n"
                "━━━━━━━━━━━━━━━━\n"
                f"• <b>User ID:</b> <code>{uid}</code>\n"
                f"• <b>Status:</b> ✅ Approved\n"
                f"• <b>Bots Hosted:</b> <code>{len(bots)} / {lim_str}</code>"
            )
            safe_edit(chat_id, msg_id, text, back_main_kb())
            return

        if data == "menu_help":
            safe_answer(call.id)
            text, kb = render_help(uid)
            safe_edit(chat_id, msg_id, text, kb)
            return

        if data == "menu_upload":
            lim = user_bot_limit(uid)
            existing = list_user_bots(uid)
            if lim is not None and len(existing) >= lim:
                safe_answer(
                    call.id,
                    f"Limit reached ({len(existing)}/{lim}). Delete your existing bot first.",
                    show_alert=True,
                )
                return
            USER_STATES[uid] = {"step": "awaiting_upload"}
            safe_answer(call.id)
            safe_edit(
                chat_id,
                msg_id,
                "<b>📤 Upload Your Bot</b>\n"
                "━━━━━━━━━━━━━━━━\n"
                "Send your bot file as a document:\n"
                "• Python script (<code>.py</code>)\n"
                "• Node.js script (<code>.js</code>)\n"
                "• Project archive (<code>.zip</code>, max 50 MB)\n\n"
                "<blockquote>Dependencies will be installed and the bot will start automatically.</blockquote>",
                cancel_kb("menu_main"),
            )
            return

        # ── Bot Actions ──────────────────────────────────────────────────
        if data.startswith("bot_"):
            parts = data.split(":", 2)
            action = parts[0]
            bot_id = parts[1] if len(parts) > 1 else ""
            b_doc = find_bot(bot_id)
            if not b_doc:
                safe_answer(call.id, "Bot not found.", show_alert=True)
                return
            if int(b_doc.get("owner", 0)) != uid and not is_owner(uid):
                safe_answer(call.id, "Permission denied.", show_alert=True)
                return
            back_cb = "admin_bots" if (int(b_doc.get("owner", 0)) != uid and is_owner(uid)) else "menu_bots"

            if action == "bot_view":
                safe_answer(call.id)
                text, kb = render_bot_view(bot_id, back_cb=back_cb)
                safe_edit(chat_id, msg_id, text, kb)
                return

            if action == "bot_start":
                safe_answer(call.id, "Starting bot...")
                safe_edit(chat_id, msg_id, f"⏳ Starting <b>{esc(b_doc['name'])}</b>...")

                def _do_start() -> None:
                    res = start_child(b_doc)
                    text, kb = render_bot_view(bot_id, back_cb=back_cb)
                    if not res.get("ok"):
                        text = f"❌ <b>Start failed:</b> {esc(res.get('error', 'unknown'))}\n\n" + text
                    safe_edit(chat_id, msg_id, text, kb)

                threading.Thread(target=_do_start, daemon=True).start()
                return

            if action == "bot_stop":
                safe_answer(call.id, "Stopping bot...")
                stop_child(bot_id, manual=True)
                text, kb = render_bot_view(bot_id, back_cb=back_cb)
                safe_edit(chat_id, msg_id, text, kb)
                return

            if action == "bot_restart":
                safe_answer(call.id, "Restarting bot...")
                safe_edit(chat_id, msg_id, f"🔄 Restarting <b>{esc(b_doc['name'])}</b>...")

                def _do_restart() -> None:
                    res = restart_child(b_doc)
                    text, kb = render_bot_view(bot_id, back_cb=back_cb)
                    if not res.get("ok"):
                        text = f"❌ <b>Restart failed:</b> {esc(res.get('error', 'unknown'))}\n\n" + text
                    safe_edit(chat_id, msg_id, text, kb)

                threading.Thread(target=_do_restart, daemon=True).start()
                return

            if action == "bot_logs":
                safe_answer(call.id)
                with _runner_lock:
                    info = RUNNING.get(bot_id)
                    lines = list(info["log"][-MAX_LOG_LINES:]) if info else []
                if not lines:
                    body = b_doc.get("last_error") or "No logs available yet."
                else:
                    body = "\n".join(lines)[-3200:]
                kb = types.InlineKeyboardMarkup(row_width=2)
                kb.add(
                    Btn("🔄 Refresh", callback_data=f"bot_logs:{bot_id}", style="success"),
                    Btn("⬅️ Back", callback_data=f"bot_view:{bot_id}", style="primary"),
                )
                safe_edit(
                    chat_id,
                    msg_id,
                    f"<b>📜 Live Logs — {esc(b_doc['name'])}</b>\n<pre>{esc(body)}</pre>",
                    kb,
                )
                return

            if action == "bot_env":
                safe_answer(call.id)
                envs = b_doc.get("env") or {}
                lines = [f"<b>⚙️ Env Vars — {esc(b_doc['name'])}</b>", "━━━━━━━━━━━━━━━━"]
                if not envs:
                    lines.append("No environment variables set.")
                else:
                    for k, v in envs.items():
                        masked = v[:3] + "•••" if len(v) > 6 else "•••"
                        lines.append(f"• <code>{esc(k)}</code> = <code>{esc(masked)}</code>")
                kb = types.InlineKeyboardMarkup(row_width=2)
                kb.add(
                    Btn("➕ Set Env", callback_data=f"bot_env_add:{bot_id}", style="success"),
                    Btn("🗑 Clear All", callback_data=f"bot_env_clear:{bot_id}", style="danger"),
                )
                kb.add(Btn("⬅️ Back", callback_data=f"bot_view:{bot_id}", style="primary"))
                safe_edit(chat_id, msg_id, "\n".join(lines), kb)
                return

            if action == "bot_env_add":
                USER_STATES[uid] = {"step": "awaiting_env", "bot_id": bot_id}
                safe_answer(call.id)
                safe_edit(
                    chat_id,
                    msg_id,
                    f"<b>➕ Set Env Vars — {esc(b_doc['name'])}</b>\n"
                    "━━━━━━━━━━━━━━━━\n"
                    "Send one or more lines in <code>KEY=VALUE</code> format.\n"
                    "Example:\n<pre>BOT_TOKEN=123456:ABC\nAPI_KEY=xyz</pre>",
                    cancel_kb(f"bot_view:{bot_id}"),
                )
                return

            if action == "bot_env_clear":
                b_doc["env"] = {}
                save_bot(b_doc)
                safe_answer(call.id, "Env vars cleared")
                text, kb = render_bot_view(bot_id, back_cb=back_cb)
                safe_edit(chat_id, msg_id, text, kb)
                return

            if action == "bot_pip":
                USER_STATES[uid] = {"step": "awaiting_pip", "bot_id": bot_id}
                safe_answer(call.id)
                safe_edit(
                    chat_id,
                    msg_id,
                    f"<b>📦 Install Python Package — {esc(b_doc['name'])}</b>\n"
                    "━━━━━━━━━━━━━━━━\n"
                    "Send package name(s) separated by space (e.g. <code>aiohttp pillow</code>).",
                    cancel_kb(f"bot_view:{bot_id}"),
                )
                return

            if action == "bot_dl":
                safe_answer(call.id, "Preparing ZIP...")
                bot_dir = Path(b_doc["dir"])
                if not bot_dir.exists():
                    safe_send(chat_id, "❌ Bot files not found.")
                    return
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                    for fp in bot_dir.rglob("*"):
                        if fp.is_file() and not any(p in _SKIP_DIR_PARTS for p in fp.parts):
                            zf.write(fp, fp.relative_to(bot_dir))
                buf.seek(0)
                buf.name = f"{safe_name(b_doc['name'])}.zip"
                try:
                    b.send_document(chat_id, buf, caption=f"📥 Backup: {b_doc['name']}")
                except Exception as exc:
                    safe_send(chat_id, f"❌ Download failed: {esc(exc)}")
                return

            if action == "bot_del_ask":
                safe_answer(call.id)
                kb = types.InlineKeyboardMarkup(row_width=2)
                kb.add(
                    Btn("🗑 Yes, Delete", callback_data=f"bot_del_yes:{bot_id}", style="danger"),
                    Btn("❌ Cancel", callback_data=f"bot_view:{bot_id}", style="primary"),
                )
                safe_edit(
                    chat_id,
                    msg_id,
                    f"<b>⚠️ Delete Bot?</b>\n"
                    f"━━━━━━━━━━━━━━━━\n"
                    f"Are you sure you want to permanently delete <b>{esc(b_doc['name'])}</b>?",
                    kb,
                )
                return

            if action == "bot_del_yes":
                safe_answer(call.id, "Deleting bot...")
                stop_child(bot_id, manual=True)
                shutil.rmtree(b_doc.get("dir", ""), ignore_errors=True)
                delete_bot_record(bot_id)
                if back_cb == "admin_bots":
                    text, kb = render_admin_panel()
                else:
                    text, kb = render_bots_list(uid)
                safe_edit(chat_id, msg_id, text, kb)
                return

        # ── Admin Panel Actions (Owner Only) ─────────────────────────────
        if data == "menu_admin" or data.startswith("admin_"):
            if not is_owner(uid):
                safe_answer(call.id, "Unauthorized.", show_alert=True)
                return

            if data == "menu_admin":
                USER_STATES.pop(uid, None)
                safe_answer(call.id)
                text, kb = render_admin_panel()
                safe_edit(chat_id, msg_id, text, kb)
                return

            if data == "admin_server":
                safe_answer(call.id)
                text, kb = render_server_status()
                safe_edit(chat_id, msg_id, text, kb)
                return

            if data == "admin_pending":
                safe_answer(call.id)
                pending = [u for u in db_load()["users"].values() if u.get("status") == "pending"]
                kb = types.InlineKeyboardMarkup(row_width=1)
                if not pending:
                    kb.add(Btn("⬅️ Admin Panel", callback_data="menu_admin", style="primary"))
                    safe_edit(chat_id, msg_id, "<b>⏳ Pending Requests</b>\n━━━━━━━━━━━━━━━━\nNo pending requests.", kb)
                    return
                lines = ["<b>⏳ Pending Requests</b>", "━━━━━━━━━━━━━━━━"]
                for u in pending[:20]:
                    uname = f"@{u['username']}" if u.get("username") else "No username"
                    lines.append(f"• <b>{esc(u.get('name', 'Unknown'))}</b> ({esc(uname)}) — <code>{u['id']}</code>")
                    kb.add(
                        Btn(f"✅ Approve {u['id']}", callback_data=f"uauth_ok:{u['id']}", style="success"),
                        Btn(f"❌ Reject {u['id']}", callback_data=f"uauth_no:{u['id']}", style="danger"),
                    )
                kb.add(Btn("⬅️ Admin Panel", callback_data="menu_admin", style="primary"))
                safe_edit(chat_id, msg_id, "\n".join(lines), kb)
                return

            if data == "admin_users":
                safe_answer(call.id)
                users = sorted(db_load()["users"].values(), key=lambda x: x.get("created_at", ""), reverse=True)
                kb = types.InlineKeyboardMarkup(row_width=1)
                lines = ["<b>👥 All Users</b>", "━━━━━━━━━━━━━━━━"]
                if not users:
                    lines.append("No users yet.")
                for u in users[:25]:
                    st = u.get("status", "pending")
                    ic = {"approved": "✅", "pending": "⏳", "rejected": "❌", "banned": "🚫"}.get(st, "•")
                    role_tag = " [OWNER]" if is_owner(int(u["id"])) else ""
                    lines.append(f"{ic} <b>{esc(u.get('name', 'Unknown'))}</b>{role_tag} — <code>{u['id']}</code>")
                    if not is_owner(int(u["id"])):
                        kb.add(
                            Btn(f"{ic} {u.get('name', 'User')} ({u['id']})", callback_data=f"admin_uview:{u['id']}", style="primary")
                        )
                kb.add(Btn("⬅️ Admin Panel", callback_data="menu_admin", style="primary"))
                safe_edit(chat_id, msg_id, "\n".join(lines), kb)
                return

            if data.startswith("admin_uview:"):
                safe_answer(call.id)
                t_uid = int(data.split(":", 1)[1])
                u = get_user(t_uid)
                if not u:
                    safe_answer(call.id, "User not found.", show_alert=True)
                    return
                ubots = list_user_bots(t_uid)
                uname = f"@{u['username']}" if u.get("username") else "None"
                text = (
                    f"<b>👤 User Details</b>\n"
                    f"━━━━━━━━━━━━━━━━\n"
                    f"• <b>ID:</b> <code>{t_uid}</code>\n"
                    f"• <b>Name:</b> {esc(u.get('name', 'Unknown'))}\n"
                    f"• <b>Username:</b> {esc(uname)}\n"
                    f"• <b>Status:</b> <code>{esc(u.get('status', 'pending'))}</code>\n"
                    f"• <b>Bots Hosted:</b> <code>{len(ubots)} / {u.get('bot_limit', 0)}</code>"
                )
                kb = types.InlineKeyboardMarkup(row_width=2)
                kb.add(
                    Btn("✅ Approve (1 Bot)", callback_data=f"admin_uset:{t_uid}:approved", style="success"),
                    Btn("❌ Reject", callback_data=f"admin_uset:{t_uid}:rejected", style="danger"),
                )
                kb.add(Btn("🚫 Ban User", callback_data=f"admin_uset:{t_uid}:banned", style="danger"))
                kb.add(Btn("⬅️ Users", callback_data="admin_users", style="primary"))
                safe_edit(chat_id, msg_id, text, kb)
                return

            if data.startswith("admin_uset:"):
                _, t_str, new_status = data.split(":", 2)
                t_uid = int(t_str)
                u = get_user(t_uid)
                if not u:
                    safe_answer(call.id, "User not found.", show_alert=True)
                    return
                u["status"] = new_status
                u["bot_limit"] = 1 if new_status == "approved" else 0
                save_user(u)
                if new_status in ("rejected", "banned"):
                    for ub in list_user_bots(t_uid):
                        stop_child(ub["id"], manual=True)
                safe_answer(call.id, f"Status updated to {new_status}")
                if new_status == "approved":
                    safe_send(t_uid, "✅ Owner ne aapka access approve kar diya hai (Limit: 1 Bot). /start bhejein.")
                elif new_status == "banned":
                    safe_send(t_uid, "🚫 Aapko is bot se ban kar diya gaya hai.")
                text, kb = render_admin_panel()
                safe_edit(chat_id, msg_id, text, kb)
                return

            if data == "admin_bots":
                safe_answer(call.id)
                all_bots = list_all_bots()
                kb = types.InlineKeyboardMarkup(row_width=1)
                lines = [f"<b>🤖 All Hosted Bots ({len(all_bots)})</b>", "━━━━━━━━━━━━━━━━"]
                if not all_bots:
                    lines.append("No bots hosted yet.")
                for ab in all_bots[:25]:
                    run = is_bot_running(ab["id"])
                    ic = "🟢" if run else "🔴"
                    lines.append(f"{ic} <b>{esc(ab['name'])}</b> (Owner: <code>{ab['owner']}</code>)")
                    kb.add(Btn(f"{ic} {ab['name']} [{ab['owner']}]", callback_data=f"bot_view:{ab['id']}", style="primary"))
                kb.add(Btn("⬅️ Admin Panel", callback_data="menu_admin", style="primary"))
                safe_edit(chat_id, msg_id, "\n".join(lines), kb)
                return

            if data == "admin_broadcast":
                USER_STATES[uid] = {"step": "awaiting_broadcast"}
                safe_answer(call.id)
                safe_edit(
                    chat_id,
                    msg_id,
                    "<b>📢 Broadcast Message</b>\n"
                    "━━━━━━━━━━━━━━━━\n"
                    "Send the text message you want to broadcast to all approved users.",
                    cancel_kb("menu_admin"),
                )
                return

        safe_answer(call.id)

    # ── Document Upload Handler ──────────────────────────────────────────────
    @b.message_handler(content_types=["document"])
    def on_document(message: types.Message) -> None:
        if message.chat.type != "private" or not message.from_user or not message.document:
            return
        uid = message.from_user.id
        if not is_user_authorized(uid):
            ensure_user_access_on_start(message)
            return

        doc = message.document
        fname = doc.file_name or "bot.py"
        ext = Path(fname).suffix.lower()
        if ext not in (".py", ".js", ".zip"):
            safe_send(
                message.chat.id,
                "❌ Only <code>.py</code>, <code>.js</code>, or <code>.zip</code> files are supported.",
                reply_markup=back_main_kb(),
            )
            return

        if (doc.file_size or 0) > MAX_UPLOAD_BYTES:
            safe_send(
                message.chat.id,
                f"❌ File too large. Max allowed size is {fmt_bytes(MAX_UPLOAD_BYTES)}.",
                reply_markup=back_main_kb(),
            )
            return

        # Enforce bot limit strictly (Owner = unlimited, Approved User = 1 bot)
        lim = user_bot_limit(uid)
        existing = list_user_bots(uid)
        if lim is not None and len(existing) >= lim:
            USER_STATES.pop(uid, None)
            safe_send(
                message.chat.id,
                f"<b>⚠️ Bot Limit Reached ({len(existing)}/{lim})</b>\n"
                "━━━━━━━━━━━━━━━━\n"
                "Aap sirf <b>1 bot</b> host kar sakte hain. Naya bot upload karne ke liye pehle purana bot delete karein.",
                reply_markup=back_main_kb(),
            )
            return

        USER_STATES.pop(uid, None)
        status_msg = safe_send(message.chat.id, f"⏳ Downloading <code>{esc(fname)}</code>...")

        def _process_upload() -> None:
            try:
                file_info = b.get_file(doc.file_id)
                raw_bytes = b.download_file(file_info.file_path)
                bot_id = f"b_{secrets.token_hex(4)}"
                bot_name = safe_name(Path(fname).stem)
                bot_dir = UPLOADS_DIR / str(uid) / bot_id
                bot_dir.mkdir(parents=True, exist_ok=True)

                if ext == ".zip":
                    safe_extract_zip(raw_bytes, bot_dir)
                else:
                    (bot_dir / safe_name(fname)).write_bytes(raw_bytes)

                kind, entry = detect_entry(bot_dir)
                if not kind or not entry:
                    shutil.rmtree(bot_dir, ignore_errors=True)
                    if status_msg:
                        safe_edit(
                            message.chat.id,
                            status_msg.message_id,
                            "❌ No valid <code>.py</code> or <code>.js</code> entry file found in upload.",
                            back_main_kb(),
                        )
                    return

                bot_doc = {
                    "id": bot_id,
                    "owner": uid,
                    "name": bot_name,
                    "dir": str(bot_dir),
                    "kind": kind,
                    "entry": entry,
                    "status": "stopped",
                    "env": {},
                    "created_at": ts_iso(),
                    "last_error": "",
                }
                save_bot(bot_doc)

                if status_msg:
                    safe_edit(
                        message.chat.id,
                        status_msg.message_id,
                        f"⚙️ Installing dependencies & starting <b>{esc(bot_name)}</b>...",
                    )

                res = start_child(bot_doc)
                text, kb = render_bot_view(bot_id)
                prefix = "✅ <b>Bot Deployed & Started!</b>\n\n" if res.get("ok") else f"⚠️ <b>Deployed, but start failed:</b> {esc(res.get('error', ''))}\n\n"
                if status_msg:
                    safe_edit(message.chat.id, status_msg.message_id, prefix + text, kb)
                else:
                    safe_send(message.chat.id, prefix + text, kb)
            except Exception as exc:
                if status_msg:
                    safe_edit(message.chat.id, status_msg.message_id, f"❌ Upload error: {esc(exc)}", back_main_kb())

        threading.Thread(target=_process_upload, daemon=True).start()

    # ── Text FSM Handler ─────────────────────────────────────────────────────
    @b.message_handler(func=lambda m: True, content_types=["text"])
    def on_text(message: types.Message) -> None:
        if message.chat.type != "private" or not message.from_user:
            return
        uid = message.from_user.id
        if not is_user_authorized(uid):
            ensure_user_access_on_start(message)
            return

        state = USER_STATES.get(uid)
        if not state:
            return

        step = state.get("step")
        raw_text = (message.text or "").strip()

        if step == "awaiting_env":
            bot_id = state["bot_id"]
            b_doc = find_bot(bot_id)
            USER_STATES.pop(uid, None)
            if not b_doc or (int(b_doc["owner"]) != uid and not is_owner(uid)):
                safe_send(message.chat.id, "❌ Bot not found.", back_main_kb())
                return
            envs = dict(b_doc.get("env") or {})
            added = 0
            for ln in raw_text.splitlines():
                if "=" in ln:
                    k, v = ln.split("=", 1)
                    k = k.strip()
                    if k and k not in SECRET_ENV_NAMES:
                        envs[k] = v.strip()
                        added += 1
            b_doc["env"] = envs
            save_bot(b_doc)
            text, kb = render_bot_view(bot_id)
            safe_send(
                message.chat.id,
                f"✅ Saved <b>{added}</b> env variable(s). Restart your bot to apply.\n\n" + text,
                reply_markup=kb,
            )
            return

        if step == "awaiting_pip":
            bot_id = state["bot_id"]
            b_doc = find_bot(bot_id)
            USER_STATES.pop(uid, None)
            if not b_doc or (int(b_doc["owner"]) != uid and not is_owner(uid)):
                safe_send(message.chat.id, "❌ Bot not found.", back_main_kb())
                return
            pkgs = [p for p in re.split(r"[\s,]+", raw_text) if re.match(r"^[a-zA-Z0-9._\-\[\]=<>!~]+$", p)]
            if not pkgs:
                safe_send(message.chat.id, "❌ Invalid package name.", back_main_kb())
                return
            msg = safe_send(message.chat.id, f"📦 Installing <code>{esc(' '.join(pkgs))}</code>...")

            def _do_pip() -> None:
                bot_dir = Path(b_doc["dir"])
                deps_dir = bot_dir / ".deps"
                deps_dir.mkdir(parents=True, exist_ok=True)
                try:
                    res = subprocess.run(
                        [sys.executable, "-m", "pip", "install", "--target", str(deps_dir), *_PIP_BASE_FLAGS, *pkgs],
                        cwd=str(bot_dir),
                        timeout=240,
                        capture_output=True,
                        text=True,
                        env=_pip_env(),
                    )
                    out_tail = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()[-900:]
                    status = "✅ Installed!" if res.returncode == 0 else f"❌ Failed (rc={res.returncode})"
                    kb = types.InlineKeyboardMarkup().add(
                        Btn("⬅️ Back to Bot", callback_data=f"bot_view:{bot_id}", style="primary")
                    )
                    if msg:
                        safe_edit(message.chat.id, msg.message_id, f"<b>{status}</b>\n<pre>{esc(out_tail)}</pre>", kb)
                except Exception as exc:
                    if msg:
                        safe_edit(message.chat.id, msg.message_id, f"❌ Error: {esc(exc)}", back_main_kb())

            threading.Thread(target=_do_pip, daemon=True).start()
            return

        if step == "awaiting_broadcast" and is_owner(uid):
            USER_STATES.pop(uid, None)
            targets = [
                int(u["id"])
                for u in db_load()["users"].values()
                if u.get("status") == "approved" and not is_owner(int(u["id"]))
            ]
            sent = fail = 0
            for tid in targets:
                if safe_send(tid, f"<b>📢 Announcement</b>\n━━━━━━━━━━━━━━━━\n{esc(raw_text)}"):
                    sent += 1
                else:
                    fail += 1
                time.sleep(0.05)
            text, kb = render_admin_panel()
            safe_send(
                message.chat.id,
                f"📢 Broadcast done — Sent: <code>{sent}</code> | Failed: <code>{fail}</code>\n\n" + text,
                reply_markup=kb,
            )
            return


# ── Main Entrypoint ──────────────────────────────────────────────────────────
def main() -> int:
    global bot, OWNER_ID

    if not TOKEN or TOKEN == "BOT_TOKEN":
        sys.exit("[x] Please set BOT_TOKEN environment variable or update BOT_TOKEN_HARDCODED in bot.py.")

    d = db_load()
    stored_owner = int(d["settings"].get("owner_id", 0) or 0)
    if OWNER_ID <= 0 and stored_owner > 0:
        OWNER_ID = stored_owner

    bot = telebot.TeleBot(TOKEN, parse_mode="HTML", threaded=True)
    register_handlers(bot)
    _start_keepalive()

    try:
        bot.set_my_commands([
            types.BotCommand("start", "Open main menu"),
            types.BotCommand("menu", "Main menu"),
            types.BotCommand("help", "How to use"),
            types.BotCommand("id", "Show your Telegram ID"),
            types.BotCommand("cancel", "Cancel current action"),
        ])
    except Exception:
        pass

    # Auto-start bots that were running before restart
    for b_doc in db_load()["bots"].values():
        if b_doc.get("status") == "running":
            try:
                start_child(b_doc)
            except Exception:
                pass

    if OWNER_ID > 0:
        safe_send(
            OWNER_ID,
            f"<b>✅ {esc(BRAND)} Online</b>\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"• <b>Owner:</b> <code>{OWNER_ID}</code> (Unlimited)\n"
            f"• <b>Total Bots:</b> <code>{len(db_load()['bots'])}</code>",
        )

    try:
        bot.remove_webhook()
        bot.delete_webhook(drop_pending_updates=True)
    except Exception:
        pass

    print(f"[bot] {BRAND} online | owner={OWNER_ID} | port={KEEPALIVE_PORT}", flush=True)
    while True:
        try:
            bot.infinity_polling(skip_pending=True, timeout=30, long_polling_timeout=25)
        except KeyboardInterrupt:
            print("\n[bot] shutting down...", flush=True)
            for bid in list(RUNNING.keys()):
                stop_child(bid, manual=False)
            return 0
        except Exception as exc:
            print(f"[bot] polling error: {exc}", flush=True)
            traceback.print_exc()
            time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
