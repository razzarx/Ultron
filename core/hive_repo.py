"""
core/hive_repo.py — read-only access to the user's private Hive repository.

The app keeps its own copy of the repository's latest commit in memory/hive_repo/
and refreshes it from GitHub when it is used. The copy is a bare git repository
with no remote and no files checked out: nothing here can write to Hive, and the
user's own working folder is never touched.

Files that hold passwords or keys are refused, because whatever is read goes on
to the AI provider. That is judged by name (_SECRET_NAME) and by content
(_SECRET_TEXT). It catches the usual forms, not every possible one.

The repository's address and the access token are settings (plugins/hive_repo.py).
This project is public and Hive is not, so neither belongs in the code.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import io
import os
from pathlib import Path
import re
import subprocess
import threading
import time

NAMESPACE = "hive_repo"

_COPY_DIR = Path(__file__).resolve().parent.parent / "memory" / "hive_repo"
_REFRESH_S = 120
_MAX_FILE = 25_000_000

_SECRET_NAME = re.compile(
    r"(^|/)("
    r"\.env(\..+)?|\.netrc|\.npmrc|\.pypirc|\.git-credentials|\.htpasswd|"
    r"id_(rsa|dsa|ecdsa|ed25519)[^/]*|"
    r"[^/]*\.(pem|key|p12|pfx|jks|keystore|kdbx|ppk|asc|gpg)|"
    r"[^/]*(api[_-]?keys?|credentials?|client[_-]secret|passwords?|passwd|secrets?)[^/]*"
    r"\.(json|ya?ml|toml|ini|cfg|conf|txt|csv|xlsx|docx|md|env)|"
    r"token[^/]*\.json"
    r")$", re.IGNORECASE)

_SECRET_TEXT = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY"
    r"|\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}|\bglpat-[\w-]{20,}"
    r"|\bAIza[\w-]{30,}|\bAQ\.[\w-]{30,}|\bya29\.[\w-]{30,}"
    r"|\bsk-[\w-]{20,}|\b[sr]k_live_\w{20,}|\bA[KS]IA[A-Z0-9]{16}\b|\bxox[abeoprs]-[\w-]{10,}"
    r"|\bntn_\w{30,}|\bsecret_\w{40,}|\bhf_[A-Za-z0-9]{30,}"
    r"|\beyJ[\w-]{15,}\.eyJ[\w-]{15,}\.[\w-]{15,}"
    r"|://[^\s/:@]+:[^\s/@]{4,}@"
    # "password: x" in prose or a table, and quoted values in code. A bare value
    # needs a digit, so a sentence about passwords does not hide its file.
    r"|(?i:\b(?:password|passwd|passphrase|парола|api[_ -]?key|secret[_ -]?key|access[_ -]?token|client[_ -]?secret|pin(?: code)?)"
    r"[ \t\"'*`]*[:=|][ \t\"'*`]*(?=[^\s\"'`|]*\d)[^\s\"'`|(){}<>\[\]]{4,}[\"'*`]*(?:\s|$|[,;|]))")


class HiveError(Exception):
    """Carries a sentence that can be shown to the user."""


@dataclass(frozen=True)
class Entry:
    path: str
    blob: str
    size: int
    linked: bool = False        # a link to another repository, not a file


_SECRET = "\0secret"         # stands in for the text of a file that holds one

_lock = threading.RLock()
_checked: dict[str, tuple[float, str]] = {}     # ref -> (when, problem or "")
_texts: dict[str, str] = {}                     # blob -> text, or _SECRET


# ── Settings ─────────────────────────────────────────────────────────────────

def _settings() -> dict:
    from memory.config_manager import get_plugin_config
    return get_plugin_config(NAMESPACE)


def _repo_name() -> str:
    given = str(_settings().get("repository") or "").strip()
    if not given:
        raise HiveError("Hive is not connected yet. Enter its GitHub address in the plugin settings.")
    # Only GitHub: the token must never be sent anywhere else.
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)?([\w.-]+/[\w.-]+?)(?:\.git)?/?", given)
    if not match:
        raise HiveError("The Hive address in the plugin settings should look like owner/name.")
    return match[1]


def is_connected() -> bool:
    """Whether the user has entered a repository and left the plugin switched on."""
    from memory.config_manager import get_plugin_enabled
    return bool(str(_settings().get("repository") or "").strip()) and get_plugin_enabled(NAMESPACE)


def _hidden_folders() -> list[str]:
    given = str(_settings().get("hidden") or "")
    return [p.strip().strip("/").lower() for p in given.split(",") if p.strip().strip("/")]


def is_hidden(path: str) -> bool:
    """True for files the user excluded and for names that mean a key or password."""
    low = path.lower()
    return bool(_SECRET_NAME.search(path)) or any(
        low == h or low.startswith(h + "/") for h in _hidden_folders())


# ── Git ──────────────────────────────────────────────────────────────────────

def _git(*args: str, token: str = "", timeout: int = 30) -> bytes:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    # Never wait for someone to type a password: there is no terminal to type in.
    env.update(LC_ALL="C", GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="echo", GCM_INTERACTIVE="never",
               GIT_SSH_COMMAND="ssh -o BatchMode=yes")
    if token:
        # Through the environment, so the token is not in the process list or on disk.
        n = int(env.get("GIT_CONFIG_COUNT") or 0)
        login = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env.update({
            f"GIT_CONFIG_KEY_{n}": "credential.helper", f"GIT_CONFIG_VALUE_{n}": "",
            f"GIT_CONFIG_KEY_{n + 1}": "http.https://github.com/.extraheader",
            f"GIT_CONFIG_VALUE_{n + 1}": f"Authorization: Basic {login}",
            "GIT_CONFIG_COUNT": str(n + 2),
        })
    try:
        done = subprocess.run(["git", "--git-dir", str(_COPY_DIR), *args], env=env, timeout=timeout,
                              stdin=subprocess.DEVNULL, capture_output=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except FileNotFoundError:
        raise HiveError("Git is not installed on this computer, and reading Hive needs it.") from None
    except subprocess.TimeoutExpired:
        raise HiveError("GitHub did not answer in time.") from None
    if done.returncode:
        raise HiveError(_explain(done.stderr.decode("utf-8", "replace"), bool(token)))
    return done.stdout


def _explain(error: str, had_token: bool) -> str:
    low = error.lower()
    if "could not resolve" in low or "failed to connect" in low or "timed out" in low:
        return "GitHub could not be reached. Check the internet connection."
    if any(s in low for s in ("authentication failed", "could not read", "not found", "403", "401",
                              "permission denied", "invalid username", "host key")):
        return ("GitHub refused the access token, or the token does not cover this repository."
                if had_token else
                "GitHub refused access. Add a read-only access token in the plugin settings.")
    if error.strip():
        print(f"[Hive repo] git: {error.strip()[:300]}")
    return "Git could not read the repository. The reason is in the console."


def _sources(name: str, token: str) -> list[str]:
    """Where to fetch from. Without a token, whatever sign-in git already has."""
    https = f"https://github.com/{name}.git"
    return [https] if token else [https, f"git@github.com:{name}.git"]


def _ref() -> str:
    # Named after the repository, so another address never shows the old one's files.
    return "refs/heads/" + hashlib.sha256(_repo_name().lower().encode()).hexdigest()[:16]


def refresh(force: bool = False) -> str:
    """Bring the copy up to date. Returns "" or, when an older copy has to do, why.
    Raises HiveError if there is no copy at all."""
    with _lock:
        name, ref = _repo_name(), _ref()
        when, problem = _checked.get(ref, (0.0, ""))
        if not force and when and time.monotonic() - when < _REFRESH_S:
            return problem
        if not (_COPY_DIR / "HEAD").exists():
            _COPY_DIR.mkdir(parents=True, exist_ok=True)
            _git("init", "--bare", "--quiet")
        token = str(_settings().get("token") or "").strip()
        first: HiveError | None = None
        for source in _sources(name, token):
            try:
                _git("fetch", "--quiet", "--depth", "1", "--no-tags", "--no-recurse-submodules",
                     "--no-write-fetch-head", source, f"+HEAD:{ref}", token=token, timeout=90)
                first = None
                break
            except HiveError as e:
                first = first or e
        if first:
            if not _has_copy(ref):
                raise first
            problem = str(first)
        else:
            problem = ""
        _checked[ref] = (time.monotonic(), problem)
        return problem


def _has_copy(ref: str) -> bool:
    try:
        _git("rev-parse", "--verify", "--quiet", ref)
        return True
    except HiveError:
        return False


def last_change() -> str:
    """Date of the newest commit in the copy."""
    return _git("log", "-1", "--format=%cs", _ref()).decode().strip()


def entries() -> list[Entry]:
    """Everything in the repository that may be read."""
    found = []
    for line in _git("ls-tree", "-r", "-z", "-l", _ref()).decode("utf-8", "replace").split("\0"):
        if not line:
            continue
        about, path = line.split("\t", 1)
        _mode, kind, blob, size = about.split()
        if not is_hidden(path) and not path.endswith(".gitkeep"):
            found.append(Entry(path, blob, 0 if size == "-" else int(size), kind == "commit"))
    return found


# ── Reading ──────────────────────────────────────────────────────────────────

def _docx(data: bytes) -> str:
    import docx
    document = docx.Document(io.BytesIO(data))
    lines = [p.text for p in document.paragraphs]
    for table in document.tables:
        lines += [" | ".join(cell.text for cell in row.cells) for row in table.rows]
    return "\n".join(lines)


def _pdf(data: bytes) -> str:
    import pdfplumber
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return "\n\n".join(page.extract_text() or "" for page in pdf.pages)


def _xlsx(data: bytes) -> str:
    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    lines = []
    for sheet in book.worksheets:
        lines.append(f"# Sheet: {sheet.title}")
        for row in sheet.iter_rows(values_only=True):
            if any(v is not None for v in row):
                lines.append(" | ".join("" if v is None else str(v) for v in row))
    return "\n".join(lines)


_READERS = {".docx": _docx, ".pdf": _pdf, ".xlsx": _xlsx, ".xlsm": _xlsx}


def read(entry: Entry) -> str:
    """The file as text. Raises HiveError when it has none or must not be read."""
    if entry.linked:
        raise HiveError(f"{entry.path} is a link to another repository. Its files are not part of Hive.")
    if is_hidden(entry.path):
        raise HiveError(f"{entry.path} is excluded, so I may not read it.")
    if entry.size > _MAX_FILE:
        raise HiveError(f"{entry.path} is too large to read.")
    text = _texts.get(entry.blob)
    if text is None:
        data = _git("cat-file", "blob", entry.blob)
        reader = _READERS.get(Path(entry.path).suffix.lower())
        if reader:
            try:
                text = reader(data)
            except Exception as e:
                raise HiveError(f"{entry.path} could not be opened: {e}") from None
        elif b"\0" in data[:8000]:
            raise HiveError(f"{entry.path} is not a text file.")
        else:
            text = data.decode("utf-8", "replace")
        text = _texts[entry.blob] = _SECRET if _SECRET_TEXT.search(text) else text
    if text == _SECRET:
        raise HiveError(f"{entry.path} seems to contain a password or key, so I may not read it.")
    return text


def find(path: str) -> Entry | list[str]:
    """The file with this path, however it was capitalised, or the closest names."""
    wanted = path.strip().strip("/").lower()
    files = entries()
    for match in (lambda p: p == wanted, lambda p: p.endswith("/" + wanted)):
        hits = [e for e in files if match(e.path.lower())]
        if len(hits) == 1:
            return hits[0]
        if hits:
            return [e.path for e in hits]
    words = re.findall(r"\w+", wanted)
    return [e.path for e in files if words and all(w in e.path.lower() for w in words)][:10]


@dataclass(frozen=True)
class Hit:
    path: str
    lines: list[tuple[int, str]]


def search(query: str, limit: int = 8, lines_each: int = 4) -> list[Hit]:
    """Files that match the words of the query, best first."""
    words = {w[:-1] if len(w) > 4 and w.endswith("s") else w
             for w in re.findall(r"\w+", query.lower()) if len(w) > 2 or w.isdigit()}
    ranked = []
    for entry in entries():
        in_path = sum(w in entry.path.lower() for w in words)
        lines: list[tuple[int, int, str]] = []
        anywhere: set[str] = set()
        try:
            text = read(entry)
        except HiveError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            low = line.lower()
            here = {w for w in words if w in low}
            if here:
                anywhere |= here
                lines.append((len(here), number, _around(line, here)))
        if not in_path and not lines:
            continue
        lines.sort(key=lambda item: (-item[0], item[1]))
        best = lines[0][0] if lines else 0
        # Words that meet in one line or in the file's name say more than words
        # scattered over a long file.
        ranked.append((3 * in_path + 2 * best + len(anywhere), entry.path,
                       sorted((n, t) for _, n, t in lines[:lines_each])))
    ranked.sort(key=lambda item: (-item[0], item[1]))
    return [Hit(path, lines) for _, path, lines in ranked[:limit]]


def _around(line: str, words: set[str], width: int = 300) -> str:
    line = line.strip()
    if len(line) <= width:
        return line
    start = max(0, min(line.lower().find(w) for w in words if w in line.lower()) - width // 3)
    return ("..." if start else "") + line[start:start + width] + "..."
