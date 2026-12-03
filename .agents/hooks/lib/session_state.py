#!/usr/bin/env python3
"""Session state and JSONL event log helpers for runtime hooks (Fail-open)."""
import contextlib
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import uuid

MAX_EVENT_LINES = 120
LOCK_STALE_SEC = 5.0
LOCK_WAIT_SEC = 2.5
_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS = {}


def _get_thread_lock(lock_file):
    key = os.path.normcase(os.path.abspath(lock_file))
    with _THREAD_LOCKS_GUARD:
        lk = _THREAD_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _THREAD_LOCKS[key] = lk
        return lk


def resolve_state_dir(env=None):
    env = env if env is not None else os.environ
    for key in ("AGENT_HOOK_STATE_DIR", "PLUGIN_DATA"):
        val = str(env.get(key) or "").strip()
        if val:
            return os.path.abspath(val)
    return os.path.join(os.path.expanduser("~"), ".cache", "agent-framework-hooks")


def sanitize_conv_id(conv_id):
    raw = str(conv_id or "").strip()
    if not raw:
        return ""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw).strip("._")
    if not cleaned:
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return cleaned[:96]


def resolve_conv_id(payload, env=None):
    env = env if env is not None else os.environ
    if isinstance(payload, dict):
        for key in ("conversationId", "conversation_id", "sessionId", "session_id", "convId"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                return sanitize_conv_id(val)
    for key in ("AGENT_CONVERSATION_ID", "CONVERSATION_ID"):
        val = str(env.get(key) or "").strip()
        if val:
            return sanitize_conv_id(val)
    return ""


def is_subagent_payload(payload, env=None):
    env = env if env is not None else os.environ
    if str(env.get("AGENT_IS_SUBAGENT") or "").strip().lower() in ("1", "true", "yes"):
        return True
    if not isinstance(payload, dict):
        return False
    if payload.get("isSubagent") is True or payload.get("is_subagent") is True:
        return True
    if payload.get("parentConversationId") or payload.get("parent_conversation_id"):
        return True
    return False


def parse_hook_payload(raw_input):
    if not isinstance(raw_input, str) or not raw_input.strip():
        return None
    try:
        data = json.loads(raw_input)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _sessions_dir(state_dir):
    return os.path.join(state_dir, "sessions")


def _events_path(state_dir, conv_id):
    return os.path.join(_sessions_dir(state_dir), f"{conv_id}.events.jsonl")


def _state_path(state_dir, conv_id):
    return os.path.join(_sessions_dir(state_dir), f"{conv_id}.state.json")


def _lock_path(state_dir, conv_id):
    return os.path.join(_sessions_dir(state_dir), f"{conv_id}.lock")


def write_file_atomic(target_path, content):
    parent = os.path.dirname(os.path.abspath(target_path))
    os.makedirs(parent, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_hook_", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        os.replace(tmp_path, target_path)
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)
        except Exception:
            pass
        raise


def _read_lock_nonce(lock_file):
    try:
        with open(lock_file, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return data.get("nonce")
    except Exception:
        pass
    return None


@contextlib.contextmanager
def with_session_lock(state_dir, conv_id, wait_sec=LOCK_WAIT_SEC):
    lock_file = _lock_path(state_dir, conv_id)
    os.makedirs(os.path.dirname(lock_file), exist_ok=True)
    tlock = _get_thread_lock(lock_file)
    t_acquired = tlock.acquire(timeout=wait_sec)
    if not t_acquired:
        yield False
        return
    deadline = time.monotonic() + wait_sec
    acquired = False
    nonce = uuid.uuid4().hex
    meta = json.dumps({"pid": os.getpid(), "nonce": nonce}, separators=(",", ":")).encode("ascii")
    try:
        while time.monotonic() < deadline:
            try:
                fd = os.open(lock_file, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, meta)
                finally:
                    os.close(fd)
                acquired = True
                break
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(lock_file) > LOCK_STALE_SEC:
                        old_nonce = _read_lock_nonce(lock_file)
                        if _read_lock_nonce(lock_file) == old_nonce:
                            os.remove(lock_file)
                        continue
                except Exception:
                    pass
                time.sleep(0.01)
            except PermissionError:
                # Windows delete-pending / sharing violation during concurrent unlink
                time.sleep(0.01)
            except Exception:
                break
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    if _read_lock_nonce(lock_file) == nonce:
                        os.remove(lock_file)
                except Exception:
                    pass
    finally:
        tlock.release()


def create_default_state():
    return {
        "version": 1,
        "event_seq": 0,
        "last_code_edit_seq": -1,
        "last_pass_test_seq": -1,
        "last_code_edit_step": -1,
        "last_pass_test_step": -1,
        "plan_write_denied": False,
        "plan_approved": False,
        "fail_streak": 0,
        "last_fail_sig": "",
        "last_stop_outcome": None,
        "last_stop_event_count": 0,
        "stall_brake_until_seq": -1,
        "governance_block_streak": 0,
        "touched_files": False,
        "test_weakened_pending": False,
        "test_weakened_reason": "",
        "test_baselines": {},
    }


def read_state(state_dir, conv_id):
    if not conv_id:
        return create_default_state()
    path = _state_path(state_dir, conv_id)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            base = create_default_state()
            base.update(data)
            return base
    except Exception:
        pass
    return create_default_state()


def write_state(state_dir, conv_id, state):
    if not conv_id:
        return
    try:
        write_file_atomic(_state_path(state_dir, conv_id), json.dumps(state, ensure_ascii=False, indent=2) + "\n")
    except Exception:
        pass


def read_events(state_dir, conv_id):
    if not conv_id:
        return []
    path = _events_path(state_dir, conv_id)
    out = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if isinstance(obj, dict):
                        out.append(obj)
                except Exception:
                    continue
    except Exception:
        pass
    return out[-MAX_EVENT_LINES:]


def append_events(state_dir, conv_id, events):
    if not conv_id or not events:
        return
    try:
        existing = read_events(state_dir, conv_id)
        combined = existing + list(events)
        if len(combined) > MAX_EVENT_LINES:
            # 截断时同时钉住最新 code_edit 与最新通过的 test_command，防互相挤出窗口
            last_edit_idx = next(
                (i for i in range(len(combined) - 1, -1, -1) if combined[i].get("kind") == "code_edit"),
                None,
            )
            last_pass_idx = next(
                (i for i in range(len(combined) - 1, -1, -1) if combined[i].get("kind") == "test_command" and combined[i].get("passed")),
                None,
            )
            pinned = {i for i in (last_edit_idx, last_pass_idx) if i is not None}
            slots = MAX_EVENT_LINES - len(pinned)
            recent = [i for i in range(len(combined) - 1, -1, -1) if i not in pinned][:slots]
            keep_indices = sorted(pinned | set(recent))
            merged = [combined[i] for i in keep_indices]
        else:
            merged = combined
        lines = "\n".join(json.dumps(e, ensure_ascii=False) for e in merged) + "\n"
        write_file_atomic(_events_path(state_dir, conv_id), lines)
    except Exception:
        pass


def clear_events(state_dir, conv_id):
    if not conv_id:
        return
    try:
        path = _events_path(state_dir, conv_id)
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        pass
