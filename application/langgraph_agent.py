import logging
import sys
import traceback
import chat
import utils
import subprocess
import agentcore_sigv4_auth

from langgraph.prebuilt import ToolNode
from typing import Literal, NotRequired
from langgraph.graph import START, END, StateGraph
from typing_extensions import Annotated, TypedDict
from langgraph.graph.message import add_messages
from langchain_core.prompts import MessagesPlaceholder, ChatPromptTemplate
from langchain_core.messages import (
    HumanMessage,
    AIMessage,
    AIMessageChunk,
    ToolMessage,
    message_chunk_to_message,
)
from langgraph.prebuilt import ToolNode
from typing import Literal
from langgraph.graph import START, END, StateGraph
from typing_extensions import Annotated, TypedDict
from langgraph.graph.message import add_messages
from urllib import parse

logging.basicConfig(
    level=logging.INFO,  
    format='%(filename)s:%(lineno)d | %(message)s',
    handlers=[
        logging.StreamHandler(sys.stderr)
    ]
)
logger = logging.getLogger("agent")

config = utils.load_config()
sharing_url = config["sharing_url"] if "sharing_url" in config else None
s3_prefix = "docs"
capture_prefix = "captures"

def s3_uri_to_console_url(uri: str, region: str) -> str:
    """Open the object in the AWS S3 console (when sharing_url is not configured)."""
    if not uri or not uri.startswith("s3://"):
        return ""
    rest = uri[5:]
    parts = rest.split("/", 1)
    bucket = parts[0]
    key = parts[1] if len(parts) > 1 else ""
    enc_key = parse.quote(key, safe="")
    return f"https://{region}.console.aws.amazon.com/s3/object/{bucket}?prefix={enc_key}"

import io, os, sys, json, traceback
import subprocess as _subprocess, pathlib as _pathlib, shutil as _shutil
import tempfile as _tempfile, glob as _glob, datetime as _datetime
import math as _math, re as _re, requests as _requests
from urllib.parse import quote
from langchain_core.tools import tool
from pathlib import Path

WORKING_DIR = os.path.dirname(os.path.abspath(__file__))
ARTIFACTS_DIR = os.path.join(WORKING_DIR, "artifacts")

_ARTIFACT_EXT = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx"})

_mpl_runtime_ready = False

def _artifact_files_mtime_snapshot() -> dict:
    """Relative path from WORKING_DIR -> mtime. Only scans under artifacts/."""
    snap = {}
    if not os.path.isdir(ARTIFACTS_DIR):
        return snap
    for dirpath, _, filenames in os.walk(ARTIFACTS_DIR):
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            try:
                rel = os.path.relpath(full, WORKING_DIR)
                snap[rel] = os.path.getmtime(full)
            except OSError:
                pass
    return snap


def _touched_artifact_paths(before: dict, after: dict) -> list:
    """Only files created or modified between pre/post execution snapshots."""
    touched = []
    for rel, mt in after.items():
        if rel not in before or before[rel] != mt:
            touched.append(rel)
    return sorted(touched)


def _paths_for_ui(relative_paths: list) -> list:
    """absolute path for Streamlit st.image."""
    out = []
    for rel in relative_paths:
            out.append(os.path.abspath(os.path.join(WORKING_DIR, rel)))
    return out


def _ensure_matplotlib_runtime():
    """Use non-interactive Agg backend, prefer CJK-capable fonts, silence headless/show noise."""
    global _mpl_runtime_ready
    if _mpl_runtime_ready:
        return
    try:
        import matplotlib

        matplotlib.use("Agg")

        import warnings

        warnings.filterwarnings(
            "ignore",
            message=r"Glyph .* missing from font",
            category=UserWarning,
        )
        warnings.filterwarnings(
            "ignore",
            message=r"FigureCanvasAgg is non-interactive.*",
            category=UserWarning,
        )

        import matplotlib.font_manager as fm
        import matplotlib as mpl

        mpl.rcParams["axes.unicode_minus"] = False
        cjk_candidates = (
            "AppleGothic",
            "Apple SD Gothic Neo",
            "Malgun Gothic",
            "NanumGothic",
            "NanumBarunGothic",
            "Noto Sans CJK KR",
            "Noto Sans KR",
        )
        mpl.rcParams["font.family"] = "sans-serif"
        mpl.rcParams["font.sans-serif"] = list(cjk_candidates) + ["DejaVu Sans", "sans-serif"]

        _mpl_runtime_ready = True
    except Exception as e:
        logger.info(f"matplotlib runtime setup skipped: {e}")
        _mpl_runtime_ready = True

_exec_globals = {
    "__builtins__": __builtins__,
    "subprocess": _subprocess,
    "json": json,
    "os": os,
    "sys": sys,
    "io": io,
    "pathlib": _pathlib,
    "shutil": _shutil,
    "tempfile": _tempfile,
    "glob": _glob,
    "datetime": _datetime,
    "math": _math,
    "re": _re,
    "requests": _requests,
    "WORKING_DIR": WORKING_DIR,
    "ARTIFACTS_DIR": ARTIFACTS_DIR,
}

import datetime
from pytz import timezone

_KOREAN_WEEKDAYS = ("월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일")

@tool
def get_current_time(format: str=f"%Y-%m-%d %H:%M:%S")->str:
    """Returns the current date and time in Asia/Seoul, including the Korean weekday.

    Example: "2026-08-08 15:51:06 (토요일)"
    """
    format = format.replace('\'','')
    now = datetime.datetime.now(timezone('Asia/Seoul'))
    timestr = f"{now.strftime(format)} ({_KOREAN_WEEKDAYS[now.weekday()]})"
    logger.info(f"timestr: {timestr}")
    
    return timestr

@tool
def execute_code(code: str) -> str:
    """Execute Python code and return stdout/stderr output.

    Use this tool to run Python code for tasks such as processing data,
    processing data, or performing computations. The execution environment
    has access to common libraries: pandas, numpy, matplotlib, seaborn, etc.
    json, csv, os, requests, etc.

    Variables and imports from previous calls persist across invocations.
    Generated files should be saved to the 'artifacts/' directory.

    Path variables (pre-defined, do NOT redefine):
    - WORKING_DIR: absolute path to application directory
    - ARTIFACTS_DIR: absolute path to artifacts directory (WORKING_DIR/artifacts)

    Args:
        code: Python code to execute.

    Returns:
        Captured stdout output, or error traceback if execution failed.
        If there is a result file, return the path of the file.            
    """
    logger.info(f"###### execute_code ######")
    os.makedirs(ARTIFACTS_DIR, exist_ok=True)
    before_files = _artifact_files_mtime_snapshot()

    old_cwd = os.getcwd()
    stdout_capture = io.StringIO()
    stderr_capture = io.StringIO()

    try:
        os.chdir(WORKING_DIR)
        old_stdout, old_stderr = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = stdout_capture, stderr_capture

        _ensure_cli_scripts_on_path()
        _ensure_user_site_on_sys_path()
        _ensure_matplotlib_runtime()
        exec(code, _exec_globals)

        sys.stdout, sys.stderr = old_stdout, old_stderr
        os.chdir(old_cwd)

        output = stdout_capture.getvalue()
        errors = stderr_capture.getvalue()

        result = ""
        if output:
            result += output
        if errors:
            result += f"\n[stderr]\n{errors}"
        if not result.strip():
            result = "Code executed successfully (no output)."

        after_files = _artifact_files_mtime_snapshot()
        touched = _touched_artifact_paths(before_files, after_files)
        artifact_rels = [
            r
            for r in touched
            if os.path.splitext(r)[1].lower() in _ARTIFACT_EXT
        ]
        other_rels = [r for r in touched if r not in artifact_rels]
        if other_rels:
            lines = "\n".join(
                os.path.abspath(os.path.join(WORKING_DIR, r)) for r in other_rels
            )
            result += f"\n[artifacts]\n{lines}"

        if artifact_rels:
            payload = {"output": result.strip()}
            payload["path"] = _paths_for_ui(artifact_rels)
            return json.dumps(payload, ensure_ascii=False)

        return result

    except Exception as e:
        sys.stdout, sys.stderr = old_stdout, old_stderr
        os.chdir(old_cwd)
        tb = traceback.format_exc()
        logger.error(f"Code execution error: {tb}")
        return f"Error executing code:\n{tb}"

@tool
def write_file(filepath: str, content: str = "") -> str:
    """Write text content to a file.

    CRITICAL: content must always be passed. Calling without content will fail.
    Never call without content. Both filepath and content are required in a single call.

    Args:
        filepath: Absolute path or path relative to WORKING_DIR.
        content: The text content to write. REQUIRED - must not be omitted. Must include full file content.

    Returns:
        A success or failure message.
    """
    if not content:
        return (
            "Error: content parameter is required. "
            "Pass the full content to save in the form write_file(filepath='path', content='content_to_save')."
        )
    logger.info(f"###### write_file: {filepath} ######")
    try:
        full_path = filepath if os.path.isabs(filepath) else os.path.join(WORKING_DIR, filepath)
        parent = os.path.dirname(full_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(full_path, "w", encoding="utf-8") as f:
            f.write(content)

        result_msg = f"File saved: {filepath}"
        return result_msg
    except Exception as e:
        return f"Failed to save file: {str(e)}"


@tool
def read_file(filepath: str) -> str:
    """Read the contents of a local file.

    Args:
        filepath: Absolute path or path relative to WORKING_DIR.

    Returns:
        The file contents as text, or an error message.
    """
    logger.info(f"###### read_file: {filepath} ######")
    try:
        full_path = filepath if os.path.isabs(filepath) else os.path.join(WORKING_DIR, filepath)
        with open(full_path, "r", encoding="utf-8") as f:
            return f.read()
    except Exception as e:
        return f"Failed to read file: {str(e)}"


@tool
def upload_file_to_s3(filepath: str) -> str:
    """Upload a local file to S3 and return the download URL.

    Args:
        filepath: Path relative to the working directory (e.g. 'artifacts/report.pdf').

    Returns:
        The download URL, or an error message.
    """
    logger.info(f"###### upload_file_to_s3: {filepath} ######")
    try:
        import boto3
        from urllib import parse as url_parse

        s3_bucket = config.get("s3_bucket")
        if not s3_bucket:
            return "S3 bucket is not configured."

        full_path = os.path.join(WORKING_DIR, filepath)
        if not os.path.exists(full_path):
            return f"File not found: {filepath}"

        content_type = utils.get_contents_type(filepath)
        s3 = boto3.client("s3", region_name=config.get("region", "us-west-2"))

        with open(full_path, "rb") as f:
            s3.put_object(Bucket=s3_bucket, Key=filepath, Body=f.read(), ContentType=content_type)

        if sharing_url:
            url = f"{sharing_url}/{url_parse.quote(filepath)}"
            return f"Upload complete: {url}"
        return f"Upload complete: {s3_uri_to_console_url(f"s3://{s3_bucket}/{filepath}", config.get("region", "us-west-2"))}"

    except Exception as e:
        return f"Upload failed: {str(e)}"

@tool
def memory_search(query: str, max_results: int = 5, min_score: float = 0.0) -> str:
    """Search across memory files (MEMORY.md and memory/*.md) for relevant information.

    Performs keyword-based search over all memory files and returns matching snippets
    ranked by relevance score.

    Args:
        query: Search query string.
        max_results: Maximum number of results to return (default: 5).
        min_score: Minimum relevance score threshold 0.0-1.0 (default: 0.0).

    Returns:
        JSON array of matching snippets with text, path, from (line), lines, and score.
    """
    import re as _re
    logger.info(f"###### memory_search: {query} ######")

    memory_root = Path(WORKING_DIR)
    memory_dir = memory_root / "memory"

    target_files = []
    memory_md = memory_root / "MEMORY.md"
    if memory_md.exists():
        target_files.append(memory_md)
    if memory_dir.exists():
        target_files.extend(sorted(memory_dir.glob("*.md"), reverse=True))

    if not target_files:
        return json.dumps([], ensure_ascii=False)

    query_lower = query.lower()
    query_tokens = [t for t in _re.split(r'\s+', query_lower) if len(t) >= 2]

    results = []
    for fpath in target_files:
        try:
            content = fpath.read_text(encoding="utf-8")
        except Exception:
            continue

        lines = content.split("\n")
        content_lower = content.lower()

        if not any(tok in content_lower for tok in query_tokens):
            continue

        window_size = 5
        for i in range(0, len(lines), window_size):
            chunk_lines = lines[i:i + window_size]
            chunk_text = "\n".join(chunk_lines)
            chunk_lower = chunk_text.lower()

            matched_tokens = sum(1 for tok in query_tokens if tok in chunk_lower)
            if matched_tokens == 0:
                continue

            score = matched_tokens / len(query_tokens) if query_tokens else 0.0

            if score >= min_score:
                rel_path = str(fpath.relative_to(memory_root))
                results.append({
                    "text": chunk_text.strip(),
                    "path": rel_path,
                    "from": i + 1,
                    "lines": len(chunk_lines),
                    "score": round(score, 3),
                })

    results.sort(key=lambda x: x["score"], reverse=True)
    results = results[:max_results]

    return json.dumps(results, indent=2, ensure_ascii=False)


@tool
def memory_get(path: str, from_line: int = 0, lines: int = 0) -> str:
    """Read a specific memory file (MEMORY.md or memory/*.md).

    Use after memory_search to get full context, or when you know the exact file path.

    Args:
        path: Workspace-relative path (e.g. "MEMORY.md", "memory/2026-03-02.md").
        from_line: Starting line number, 1-indexed (0 = read from beginning).
        lines: Number of lines to read (0 = read entire file).

    Returns:
        JSON with 'text' (file content) and 'path'. Returns empty text if file doesn't exist.
    """
    logger.info(f"###### memory_get: {path} ######")

    full_path = Path(WORKING_DIR) / path

    if not full_path.exists():
        return json.dumps({"text": "", "path": path}, ensure_ascii=False)

    try:
        content = full_path.read_text(encoding="utf-8")

        if from_line > 0 or lines > 0:
            all_lines = content.split("\n")
            start = max(0, from_line - 1)
            if lines > 0:
                end = start + lines
                content = "\n".join(all_lines[start:end])
            else:
                content = "\n".join(all_lines[start:])

        return json.dumps({"text": content, "path": path}, ensure_ascii=False)

    except Exception as e:
        return json.dumps({"text": f"Error reading file: {e}", "path": path}, ensure_ascii=False)

def _ensure_cli_scripts_on_path() -> None:
    """Prepend pip user script dir so CLIs (e.g. browser-use) resolve in subprocess."""
    import site
    import sysconfig

    extra: list[str] = []
    user_base = getattr(site, "USER_BASE", None)
    if user_base:
        user_bin = os.path.join(user_base, "bin")
        if os.path.isdir(user_bin):
            extra.append(user_bin)
    try:
        scripts = sysconfig.get_path("scripts")
        if scripts and os.path.isdir(scripts):
            extra.append(scripts)
    except Exception:
        pass
    path = os.environ.get("PATH", "")
    parts = [p for p in path.split(os.pathsep) if p]
    for d in reversed(extra):
        if d and d not in parts:
            parts.insert(0, d)
    os.environ["PATH"] = os.pathsep.join(parts)


def _ensure_user_site_on_sys_path() -> None:
    """Expose pip --user site-packages to this process (and PYTHONPATH for children).

    Runtime runs as appuser, so `pip install` lands under ~/.local. site.py only
    adds USER_SITE at interpreter startup if that directory already exists; packages
    installed later (bash/execute_code) stay invisible until we addsitedir here.
    """
    import site

    try:
        user_site = site.getusersitepackages()
    except Exception:
        return
    if not user_site or not os.path.isdir(user_site):
        return

    # addsitedir also honors .pth files; skip if already on path
    if user_site not in sys.path:
        site.addsitedir(user_site)

    py_path = os.environ.get("PYTHONPATH", "")
    parts = [p for p in py_path.split(os.pathsep) if p]
    if user_site not in parts:
        parts.insert(0, user_site)
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)


class _UserSiteRefreshFinder:
    """Refresh USER_SITE on import so mid-exec `pip install` + `import` works."""

    def find_spec(self, fullname, path=None, target=None):  # noqa: ARG002
        import site

        try:
            user_site = site.getusersitepackages()
        except Exception:
            return None
        if user_site and os.path.isdir(user_site) and user_site not in sys.path:
            _ensure_user_site_on_sys_path()
        return None


def _install_user_site_import_hook() -> None:
    if any(isinstance(f, _UserSiteRefreshFinder) for f in sys.meta_path):
        return
    sys.meta_path.insert(0, _UserSiteRefreshFinder())


_install_user_site_import_hook()

@tool
def bash(command: str) -> str:
    """Execute a bash command and return the result"""
    logger.info(f"###### bash: {command} ######")
    _ensure_cli_scripts_on_path()
    _ensure_user_site_on_sys_path()
    result = subprocess.run(
        command, shell=True, capture_output=True, text=True,
        cwd=WORKING_DIR, timeout=300,
        env=os.environ,
    )
    # pip install may have just created ~/.local/.../site-packages
    _ensure_user_site_on_sys_path()
    parts = []
    if result.stdout:
        parts.append(f"STDOUT:\n{result.stdout}")
    if result.stderr:
        parts.append(f"STDERR:\n{result.stderr}")
    if result.returncode != 0:
        parts.append(f"Return code: {result.returncode}")
    return "\n".join(parts) if parts else "(no output)"




def get_builtin_tools() -> list:
    """Return the list of built-in tools for the skill-aware agent."""

    if config.get("sharing_url"):
        return [execute_code, write_file, read_file, bash, upload_file_to_s3, get_current_time]
    else:
        return [execute_code, write_file, read_file, bash, get_current_time]

class State(TypedDict):
    messages: Annotated[list, add_messages]
    artifacts: list
    conversation_summary: NotRequired[str]
    conversation_summary_through: NotRequired[int]

# Cap ToolMessage payloads before they enter LLM context / checkpointer.
# Codex-local style: token budget, head+tail middle truncate, no LLM summarize.
_APPROX_BYTES_PER_TOKEN = 4  # Codex APPROX_BYTES_PER_TOKEN
TOOL_RESULT_MAX_TOKENS = 10_000

# Conversation compaction (OpenAI Codex local-style):
# trigger at 90% of model context window (hard 95%); keep recent user messages
# (≤20k tokens) + always preserve last Human→end tail for Bedrock tool pairs.
COMPACTION_TRIGGER_FRACTION = 0.90
COMPACTION_HARD_FRACTION = 0.95
COMPACTION_RETAIN_USER_TOKENS = 20_000
COMPACTION_SUMMARY_TARGET_CHARS = 8_000
COMPACTION_DEFAULT_CONTEXT_WINDOW = 200_000
_CONVERSATION_SUMMARY_MARKER = "[conversation summary]"


def approx_tokens_from_text(text: str) -> int:
    """Codex-style token estimate: ceil(utf8_bytes / 4)."""
    if not text:
        return 0
    raw = text if isinstance(text, str) else str(text)
    return (len(raw.encode("utf-8")) + _APPROX_BYTES_PER_TOKEN - 1) // _APPROX_BYTES_PER_TOKEN


def _tool_content_to_text(content) -> str:
    """Normalize ToolMessage.content to a single string for size checks."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                if "text" in item:
                    parts.append(str(item["text"]))
                elif "content" in item:
                    parts.append(str(item["content"]))
                else:
                    parts.append(str({k: v for k, v in item.items() if k != "id"}))
            else:
                parts.append(str(item))
        return "\n".join(parts)
    return str(content)


def _utf8_prefix(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def _utf8_suffix(text: str, max_bytes: int) -> str:
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[-max_bytes:].decode("utf-8", errors="ignore")


def truncate_middle_with_token_budget(
    content: str,
    *,
    max_tokens: int = TOOL_RESULT_MAX_TOKENS,
) -> str:
    """Codex-style middle truncate: keep head+tail, drop the middle.

    Retained text budget is ``max_tokens`` (approx bytes/4), split 50/50.
    The truncation marker and warning header are outside that budget.
    """
    if not content:
        return content
    if max_tokens <= 0:
        return (
            "Warning: truncated tool output (original token count: "
            f"{approx_tokens_from_text(content)})\n"
            f"…{approx_tokens_from_text(content)} tokens truncated…"
        )

    total_tokens = approx_tokens_from_text(content)
    max_bytes = max_tokens * _APPROX_BYTES_PER_TOKEN
    encoded_len = len(content.encode("utf-8"))
    if total_tokens <= max_tokens or encoded_len <= max_bytes:
        return content

    left_budget = max_bytes // 2
    right_budget = max_bytes - left_budget
    head = _utf8_prefix(content, left_budget)
    tail = _utf8_suffix(content, right_budget)
    removed_tokens = max(
        1,
        total_tokens - approx_tokens_from_text(head) - approx_tokens_from_text(tail),
    )
    marker = f"…{removed_tokens} tokens truncated…"
    header = f"Warning: truncated tool output (original token count: {total_tokens})\n"
    return f"{header}{head}{marker}{tail}"


# Backward-compatible name used by older call sites/tests.
def truncate_tool_result_text(
    content: str,
    *,
    max_tokens: int = TOOL_RESULT_MAX_TOKENS,
    max_chars: int | None = None,
    budget_remaining: int | None = None,
) -> str:
    """Truncate a tool result (Codex head+tail). ``max_chars`` is converted to tokens."""
    limit = max_tokens
    if max_chars is not None:
        # Legacy char budgets → approximate token budget.
        limit = max(0, max_chars // _APPROX_BYTES_PER_TOKEN)
    if budget_remaining is not None:
        # Legacy callers passed char remaining; treat as token remaining when
        # max_chars was not set and the value is small enough to be tokens,
        # otherwise convert from chars.
        if max_chars is not None or budget_remaining > TOOL_RESULT_MAX_TOKENS * 2:
            limit = min(limit, max(0, budget_remaining // _APPROX_BYTES_PER_TOKEN))
        else:
            limit = min(limit, max(0, budget_remaining))
    return truncate_middle_with_token_budget(content, max_tokens=limit)


def cap_tool_messages(
    messages: list,
    *,
    per_result_max_tokens: int = TOOL_RESULT_MAX_TOKENS,
    # Legacy aliases (chars → tokens). Prefer per_result_max_tokens.
    per_result_max: int | None = None,
    turn_max: int | None = None,
    summarize: bool = False,
) -> list:
    """Cap each ToolMessage with Codex head+tail truncation (no LLM summarize).

    ``summarize`` is ignored (kept for call-site compatibility). ``turn_max`` is
    unused: Codex caps per result, not per Human-turn aggregate.
    """
    del summarize, turn_max  # Codex: no summarize, no turn aggregate budget.
    if not messages:
        return messages
    limit = per_result_max_tokens
    if per_result_max is not None:
        limit = max(0, int(per_result_max) // _APPROX_BYTES_PER_TOKEN)

    out: list = []
    for msg in messages:
        if not isinstance(msg, ToolMessage):
            out.append(msg)
            continue
        text = _tool_content_to_text(msg.content)
        name = getattr(msg, "name", None)
        capped = truncate_middle_with_token_budget(text, max_tokens=limit)
        if capped != text:
            logger.info(
                "tool result truncated (codex middle): tool_call_id=%s "
                "%s→%s tokens (limit=%s)",
                getattr(msg, "tool_call_id", None),
                approx_tokens_from_text(text),
                approx_tokens_from_text(capped),
                limit,
            )
        kwargs = {"content": capped, "tool_call_id": msg.tool_call_id}
        if name:
            kwargs["name"] = name
        out.append(ToolMessage(**kwargs))
    return out


def _cap_tool_node_result(result, *, summarize: bool = False):
    """Apply tool-result caps to a ToolNode return value ({messages: [...]})."""
    del summarize  # No LLM summarization for tool results.
    if not isinstance(result, dict):
        return result
    msgs = result.get("messages")
    if not msgs:
        return result
    capped = cap_tool_messages(list(msgs))
    updated = dict(result)
    updated["messages"] = capped
    return updated

def approx_tokens_for_message(msg) -> int:
    tokens = approx_tokens_from_text(_tool_content_to_text(getattr(msg, "content", "")))
    if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
        # Cheap stand-in for tool-call JSON overhead.
        tokens += approx_tokens_from_text(str(msg.tool_calls))
    return tokens


def approx_tokens_for_messages(messages: list) -> int:
    return sum(approx_tokens_for_message(m) for m in messages)


def get_model_context_window(
    model_id: str | None = None,
    model_type: str | None = None,
) -> int:
    """Best-effort context window for compaction trigger math."""
    mid = (model_id or "").lower()
    # Extended / 1M-class Claude IDs (and explicit 1m markers).
    if any(
        key in mid
        for key in (
            "fable",
            "mythos",
            "claude-sonnet-5",
            "claude-opus-5",
            "claude-opus-4-6",
            "claude-opus-4-7",
            "claude-opus-4-8",
            "claude-sonnet-4-6",
            "claude-haiku-5",
            ":1m",
            "-1m",
            "1m-context",
        )
    ):
        return 1_000_000
    if "openai" in mid or "gpt-" in mid or (model_type or "") == "openai":
        # Codex bundled catalog default-ish window.
        return 272_000
    if (model_type or "") in ("nova", "ergo"):
        return 300_000
    return COMPACTION_DEFAULT_CONTEXT_WINDOW


def _usage_total_tokens(msg) -> int | None:
    usage = getattr(msg, "usage_metadata", None) or {}
    if not isinstance(usage, dict):
        return None
    total = usage.get("total_tokens")
    if total:
        return int(total)
    inp = int(usage.get("input_tokens") or 0)
    out = int(usage.get("output_tokens") or 0)
    if inp or out:
        return inp + out
    return None


def estimate_model_input_tokens(
    messages: list,
    *,
    prior_summary: str = "",
    prior_through: int = 0,
) -> int:
    """Estimate tokens for the current model-input view (summary + uncovered tail)."""
    through = max(0, min(int(prior_through or 0), len(messages)))
    summary = (prior_summary or "").strip()
    summary_tokens = (
        approx_tokens_from_text(
            summary
            if summary.startswith(_CONVERSATION_SUMMARY_MARKER)
            else f"{_CONVERSATION_SUMMARY_MARKER}\n\n{summary}"
        )
        if through > 0 and summary
        else 0
    )

    # Prefer last API usage as anchor; estimate only messages after that AIMessage.
    anchor_idx = None
    anchor_tokens = None
    for i in range(len(messages) - 1, -1, -1):
        if i < through:
            break
        total = _usage_total_tokens(messages[i])
        if total is not None:
            anchor_idx = i
            anchor_tokens = total
            break

    if anchor_tokens is not None and anchor_idx is not None:
        tail_after = approx_tokens_for_messages(messages[anchor_idx + 1 :])
        # usage total includes prior prompt+completion; treat as upper bound for
        # the prefix through this AIMessage, then add newer tool/user tokens.
        covered = max(anchor_tokens, summary_tokens)
        return covered + tail_after

    tail = messages[through:] if through > 0 else messages
    return summary_tokens + approx_tokens_for_messages(tail)


def _human_turn_indices(messages: list) -> list[int]:
    return [i for i, msg in enumerate(messages) if isinstance(msg, HumanMessage)]


def _is_conversation_summary_message(msg) -> bool:
    if not isinstance(msg, HumanMessage):
        return False
    text = _tool_content_to_text(getattr(msg, "content", "")).lstrip()
    return text.startswith(_CONVERSATION_SUMMARY_MARKER)


def _format_messages_for_conversation_summary(messages: list) -> str:
    """Compact text rendering for the conversation summarizer."""
    parts: list[str] = []
    for msg in messages:
        if isinstance(msg, HumanMessage):
            role = "User"
        elif isinstance(msg, AIMessage):
            role = "Assistant"
        elif isinstance(msg, ToolMessage):
            name = getattr(msg, "name", None) or "tool"
            role = f"Tool:{name}"
        else:
            role = type(msg).__name__
        text = _tool_content_to_text(getattr(msg, "content", ""))
        if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
            names = []
            for tc in msg.tool_calls:
                if isinstance(tc, dict):
                    names.append(str(tc.get("name") or "tool"))
                else:
                    names.append(str(getattr(tc, "name", None) or "tool"))
            if names:
                text = (text + "\n" if text else "") + f"[tool_calls: {', '.join(names)}]"
        if len(text) > 4_000:
            text = text[:4_000] + f"\n…[truncated for summary prep: {len(text)} chars]"
        parts.append(f"{role}:\n{text}")
    return "\n\n".join(parts)


def _conversation_summary_message(summary: str) -> HumanMessage:
    body = summary.strip()
    if not body.startswith(_CONVERSATION_SUMMARY_MARKER):
        body = f"{_CONVERSATION_SUMMARY_MARKER}\n\n{body}"
    return HumanMessage(content=body)


def _retain_recent_user_messages(
    messages: list,
    *,
    before_index: int,
    max_tokens: int,
) -> list:
    """Codex-style: keep recent real user messages newest-first within a token budget."""
    if max_tokens <= 0 or before_index <= 0:
        return []
    selected: list = []
    used = 0
    for i in range(before_index - 1, -1, -1):
        msg = messages[i]
        if not isinstance(msg, HumanMessage):
            continue
        if _is_conversation_summary_message(msg):
            continue
        cost = approx_tokens_for_message(msg)
        if selected and used + cost > max_tokens:
            break
        if not selected and cost > max_tokens:
            # Truncate the single oversized user message to fit the budget.
            text = _tool_content_to_text(msg.content)
            # Approximate char budget from token budget (bytes/4); keep UTF-8 safe cut.
            byte_budget = max_tokens * _APPROX_BYTES_PER_TOKEN
            encoded = text.encode("utf-8")[:byte_budget]
            truncated = encoded.decode("utf-8", errors="ignore")
            selected.append(HumanMessage(content=truncated))
            used = max_tokens
            break
        selected.append(msg)
        used += cost
        if used >= max_tokens:
            break
    selected.reverse()
    return selected


def summarize_conversation_segment(
    messages: list,
    *,
    prior_summary: str = "",
    target_chars: int = COMPACTION_SUMMARY_TARGET_CHARS,
) -> str | None:
    """Codex-style handoff summary for a conversation segment."""
    if not messages and not prior_summary:
        return None
    try:
        from langchain_core.prompts import ChatPromptTemplate

        transcript = _format_messages_for_conversation_summary(messages)
        system = (
            "You are performing a CONTEXT CHECKPOINT COMPACTION.\n"
            "Create a handoff summary for another LLM that will resume the task.\n"
            "Include sections:\n"
            "- Progress and decisions\n"
            "- Constraints and user preferences\n"
            "- Next steps / remaining work\n"
            "- Critical data (URLs, file paths, errors, numbers, identifiers)\n"
            "Drop boilerplate and raw tool dumps.\n"
            "Write in the same language as the conversation when clear; otherwise Korean.\n"
            f"Hard limit: under {target_chars} characters. Reply with the summary only."
        )
        if prior_summary.strip():
            human = (
                "Existing checkpoint summary:\n"
                f"<prior_summary>\n{prior_summary.strip()}\n</prior_summary>\n\n"
                "New messages to fold in:\n"
                f"<messages>\n{transcript}\n</messages>\n\n"
                "Extend the checkpoint summary to include the new messages."
            )
        else:
            human = (
                "Create the checkpoint handoff summary for this conversation:\n"
                f"<messages>\n{transcript}\n</messages>"
            )
        prompt = ChatPromptTemplate.from_messages(
            [("system", system), ("human", "{payload}")]
        )
        llm = chat.get_chat()
        result = (prompt | llm).invoke({"payload": human})
        summary = chat._content_to_text(getattr(result, "content", result)).strip()
        if not summary:
            raise RuntimeError("empty conversation summary from LLM")
        if len(summary) > target_chars:
            summary = summary[:target_chars]
        return summary
    except Exception:
        logger.warning(
            "conversation summarization failed (msgs=%s, prior=%s); "
            "will fall back to retain-users + current-turn tail",
            len(messages),
            bool(prior_summary),
            exc_info=True,
        )
        return None


def compact_messages_for_model(
    messages: list,
    *,
    prior_summary: str = "",
    prior_through: int = 0,
    context_window: int = COMPACTION_DEFAULT_CONTEXT_WINDOW,
    trigger_fraction: float = COMPACTION_TRIGGER_FRACTION,
    hard_fraction: float = COMPACTION_HARD_FRACTION,
    retain_user_tokens: int = COMPACTION_RETAIN_USER_TOKENS,
    summarize: bool = True,
) -> tuple[list, str, int]:
    """Codex-local compaction for model input only (checkpointer unchanged).

    Layout after compaction:
    ``[summary] + retained_recent_users + current_turn_tail``
    where ``current_turn_tail`` is messages from the last HumanMessage to the end
    (preserves Bedrock tool_use/tool_result pairs).
    """
    if not messages:
        return messages, prior_summary or "", 0

    window = max(1, int(context_window or COMPACTION_DEFAULT_CONTEXT_WINDOW))
    trigger = int(window * trigger_fraction)
    hard_cap = int(window * hard_fraction)
    through = max(0, min(int(prior_through or 0), len(messages)))
    summary = (prior_summary or "").strip()

    def _build_view(
        sum_text: str,
        start: int,
        *,
        user_token_budget: int,
    ) -> list:
        if start <= 0 and not sum_text:
            return list(messages)
        out: list = []
        if sum_text:
            out.append(_conversation_summary_message(sum_text))
        if user_token_budget > 0 and start > 0:
            out.extend(
                _retain_recent_user_messages(
                    messages, before_index=start, max_tokens=user_token_budget
                )
            )
        out.extend(messages[start:])
        return out

    estimate = estimate_model_input_tokens(
        messages, prior_summary=summary, prior_through=through
    )
    if estimate <= trigger:
        return (
            _build_view(summary, through, user_token_budget=retain_user_tokens),
            summary,
            through,
        )

    human_indices = _human_turn_indices(messages)
    if not human_indices:
        return (
            _build_view(summary, through, user_token_budget=retain_user_tokens),
            summary,
            through,
        )

    last_human = human_indices[-1]
    # Nothing older than the current turn to fold.
    if last_human <= through:
        logger.info(
            "compaction at current-turn boundary but still over trigger "
            f"(through={through} last_human={last_human} tokens≈{estimate} "
            f"trigger={trigger})"
        )
        budget = retain_user_tokens
        view = _build_view(summary, last_human, user_token_budget=budget)
        # Hard cap: shrink retained users if still too large.
        if approx_tokens_for_messages(view) > hard_cap and budget > 0:
            budget = max(0, budget // 4)
            view = _build_view(summary, last_human, user_token_budget=budget)
        return view, summary, through if through > last_human else last_human

    to_fold = messages[through:last_human]
    new_summary = None
    if summarize and to_fold:
        new_summary = summarize_conversation_segment(
            to_fold,
            prior_summary=summary,
            target_chars=COMPACTION_SUMMARY_TARGET_CHARS,
        )

    effective_summary = new_summary or summary
    budget = retain_user_tokens
    view = _build_view(
        effective_summary, last_human, user_token_budget=budget
    )
    view_tokens = approx_tokens_for_messages(view)
    if view_tokens > hard_cap and budget > 0:
        budget = max(0, budget // 4)
        view = _build_view(
            effective_summary, last_human, user_token_budget=budget
        )
        view_tokens = approx_tokens_for_messages(view)

    if new_summary:
        logger.info(
            "compacted conversation (codex-local): folded %s messages "
            "(≈%s→≈%s tokens), through=%s retain_user_tokens=%s",
            len(to_fold),
            estimate,
            view_tokens,
            last_human,
            budget,
        )
        return view, new_summary, last_human

    logger.info(
        "compaction fallback without new summary (codex-local): "
        "through=%s folded=%s prior_summary=%s",
        last_human,
        len(to_fold),
        bool(summary),
    )
    return view, summary, last_human




    human_indices = [i for i, msg in enumerate(messages) if isinstance(msg, HumanMessage)]
    if len(human_indices) <= max_turns:
        return messages

    return messages[human_indices[-max_turns]:]


async def call_model(state: State, config):
    conversation_summary = state.get("conversation_summary") or ""
    conversation_summary_through = int(state.get("conversation_summary_through") or 0)
    logger.info(f"###### call_model ######")

    last_message = state['messages'][-1]
    logger.info(f"last message: {last_message}")
    
    artifacts = state['artifacts'] if 'artifacts' in state else []

    tools = config.get("configurable", {}).get("tools", None)
    system_prompt = config.get("configurable", {}).get("system_prompt", None)
    
    if system_prompt:
        system = system_prompt
    else:
        system = (
            "당신의 이름은 서연이고, 질문에 친근한 방식으로 대답하도록 설계된 대화형 AI입니다.\n"
            "상황에 맞는 구체적인 세부 정보를 충분히 제공합니다.\n"
            "모르는 질문을 받으면 솔직히 모른다고 말합니다.\n"
            "결과 파일이 있으면 upload_file_to_s3로 업로드하여 URL을 제공합니다.\n"
            "한국어로 답변하세요.\n"

            "An agent orchestrates the following workflow:\n"
            "1. Receives user input\n"
            "2. Processes the input using a language model\n"
            "3. Decides whether to use tools to gather information or perform actions\n"
            "4. Executes those tools and receives results\n"
            "5. Continues reasoning with the new information\n"
            "6. Produces a final response\n"
        )

    # Use reasoning_mode with fallback to default
    reasoning_mode = getattr(chat, 'reasoning_mode', 'Disable')
    active_model_id = getattr(chat, "model_id", None)
    active_model_type = getattr(chat, "model_type", None)
    chatModel = chat.get_chat(extended_thinking=reasoning_mode)
    
    # Ensure tools is not None before binding
    if tools is None:
        logger.warning("tools is None, using empty list")
        tools = []
    
    model = chatModel.bind_tools(tools)

    try:
        messages = []
        for msg in state["messages"]:
            if isinstance(msg, ToolMessage):
                content = msg.content
                if isinstance(content, list):
                    text_parts = []
                    for item in content:
                        if isinstance(item, dict):
                            # Remove 'id' field if present, but keep other fields
                            item_clean = {k: v for k, v in item.items() if k != 'id'}
                            if 'text' in item_clean:
                                text_parts.append(item_clean['text'])
                            elif 'content' in item_clean:
                                text_parts.append(str(item_clean['content']))
                        elif isinstance(item, str):
                            text_parts.append(item)
                    content = '\n'.join(text_parts) if text_parts else str(content)
                elif not isinstance(content, str):
                    content = str(content)
                
                # Create ToolMessage without 'name' field (Bedrock doesn't accept it)
                tool_msg = ToolMessage(
                    content=content,
                    tool_call_id=msg.tool_call_id
                )
                messages.append(tool_msg)
            else:
                messages.append(msg)


        if chat.uses_adaptive_thinking():
            messages = chat.sanitize_messages_for_bedrock(messages)
        
        messages = cap_tool_messages(messages)

        messages, conversation_summary, conversation_summary_through = (
            compact_messages_for_model(
                messages,
                prior_summary=conversation_summary,
                prior_through=conversation_summary_through,
                context_window=get_model_context_window(
                    active_model_id, active_model_type
                ),
            )
        )

        prompt = ChatPromptTemplate.from_messages(
            [
                ("system", system),
                MessagesPlaceholder(variable_name="messages"),
            ]
        )
        chain = prompt | model

        # Stream tokens/chunks to the graph via astream (use with stream_mode="messages")
        accumulated: AIMessageChunk | None = None
        async for chunk in chain.astream({"messages": messages}):
            if accumulated is None:
                accumulated = chunk
            else:
                accumulated = accumulated + chunk

        if accumulated is None:
            response = AIMessage(content="답변을 찾지 못하였습니다.")
        else:
            merged = message_chunk_to_message(accumulated)
            response = merged if isinstance(merged, AIMessage) else AIMessage(
                content=getattr(merged, "content", str(merged))
            )
        if chat.uses_adaptive_thinking():
            response = chat.sanitize_messages_for_bedrock([response])[0]
        logger.info(f"response of call_model: {response}")

    except Exception:
        response = AIMessage(content="답변을 찾지 못하였습니다.")

        err_msg = traceback.format_exc()
        logger.info(f"error message: {err_msg}")

    return {
        "messages": [response],
        "artifacts": artifacts,
        "conversation_summary": conversation_summary,
        "conversation_summary_through": conversation_summary_through,
    }

async def should_continue(state: State, config) -> Literal["continue", "end"]:
    logger.info(f"###### should_continue ######")

    messages = state["messages"]    
    last_message = messages[-1]
    
    if isinstance(last_message, AIMessage) and last_message.tool_calls:
        tool_name = last_message.tool_calls[-1]['name']
        logger.info(f"--- CONTINUE: {tool_name} ---")

        tool_args = last_message.tool_calls[-1]['args']

        if last_message.content:
            logger.info(f"last_message: {last_message.content}")

        logger.info(f"tool_name: {tool_name}, tool_args: {tool_args}")

        return "continue"
    else:
        logger.info(f"--- END ---")
        return "end"

def buildChatAgent(tools):
    tool_node = ToolNode(tools, handle_tool_errors=True)

    workflow = StateGraph(State)

    workflow.add_node("agent", call_model)
    workflow.add_node("action", tool_node)
    workflow.add_edge(START, "agent")
    workflow.add_conditional_edges(
        "agent",
        should_continue,
        {
            "continue": "action",
            "end": END,
        },
    )
    workflow.add_edge("action", "agent")

    return workflow.compile() 

async def plan_node(state: State, config):
    logger.info(f"###### plan_node ######")

    notification_queue = config.get("configurable", {}).get("notification_queue", None)

    system=(
        "For the given objective, come up with a simple step by step plan."
        "This plan should involve individual tasks, that if executed correctly will yield the correct answer." 
        "Do not add any superfluous steps."
        "The result of the final step should be the final answer. Make sure that each step has all the information needed."
        "The plan should be returned in <plan> tag."
    )

    chatModel = chat.get_chat(extended_thinking="Disable")
    
    try:
        prompt = ChatPromptTemplate.from_messages(
            [
                ("system", system),
                MessagesPlaceholder(variable_name="messages"),
            ]
        )
        chain = prompt | chatModel

        plan_messages = state["messages"]
        if chat.uses_adaptive_thinking():
            plan_messages = chat.sanitize_messages_for_bedrock(plan_messages)
        result = await chain.ainvoke(plan_messages)
        # logger.info(f"result of plan_node: {result.content}")

        plan = result.content[result.content.find('<plan>')+6:result.content.find('</plan>')]
        logger.info(f"plan: {plan}")

        plan = plan.strip()
        response = HumanMessage(content="다음의 plan을 참고하여 답변하세요.\n" + plan)

        if notification_queue is not None:
            chat.add_notification(notification_queue, '계획:\n' + plan)

    except Exception:
        response = HumanMessage(content="")

        err_msg = traceback.format_exc()
        logger.info(f"error message: {err_msg}")

    return {"messages": [response]}

def buildChatAgentWithPlan(tools):
    tool_node = ToolNode(tools, handle_tool_errors=True)

    workflow = StateGraph(State)

    workflow.add_node("plan", plan_node)
    workflow.add_node("agent", call_model)
    workflow.add_node("action", tool_node)
    workflow.add_edge(START, "plan")
    workflow.add_edge("plan", "agent")
    workflow.add_conditional_edges(
        "agent",
        should_continue,
        {
            "continue": "action",
            "end": END,
        },
    )
    workflow.add_edge("action", "agent")

    return workflow.compile() 

def buildChatAgentWithHistory(tools):
    tool_node = ToolNode(tools, handle_tool_errors=True)

    workflow = StateGraph(State)

    workflow.add_node("agent", call_model)
    workflow.add_node("action", tool_node)
    workflow.add_edge(START, "agent")
    workflow.add_conditional_edges(
        "agent",
        should_continue,
        {
            "continue": "action",
            "end": END,
        },
    )
    workflow.add_edge("action", "agent")

    return workflow.compile(
        checkpointer=chat.checkpointer,
        store=chat.memorystore
    )

def load_multiple_mcp_server_parameters(mcp_json: dict):
    """Build per-server configs compatible with langchain.mcp.MCPAdapter / MCPConfig."""
    mcpServers = mcp_json.get("mcpServers")
  
    server_info = {}
    if mcpServers is not None:
        for server_name, cfg in mcpServers.items():
            if cfg.get("type") in ("streamable_http", "http", "streamable-http"):
                connection = {
                    "transport": "http",
                    "url": cfg.get("url"),
                    "headers": cfg.get("headers", {})
                }
                if cfg.get("auth_type") == "aws_sigv4":
                    connection["auth"] = agentcore_sigv4_auth.AgentCoreSigV4Auth(
                        region=cfg.get("auth_region", "us-west-2"),
                        service=cfg.get("auth_service", "bedrock-agentcore"),
                    )
                server_info[server_name] = connection
            else:
                command = cfg.get("command", "")
                args = cfg.get("args", [])
                env = cfg.get("env", {})
                
                server_info[server_name] = {
                    "transport": "stdio",
                    "command": command,
                    "args": args,
                    "env": env                    
                }
    return server_info

