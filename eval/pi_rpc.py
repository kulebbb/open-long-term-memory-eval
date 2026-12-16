from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from . import config
from .pricing import cny_cost_from_pi_usage


class PiRPCError(RuntimeError):
    def __init__(self, message: str, *, cost_usd: float = 0.0, tokens: dict | None = None):
        super().__init__(message)
        self.cost_usd = cost_usd
        self.tokens = tokens or {}


class PiRPC:
    """Minimal JSONL RPC client for one pi agent session process."""

    def __init__(self, *, cwd: Path, system_prompt: Path, skill_paths: list[Path], agent_dir: Path,
                 home_dir: Path, model: str, thinking: str, log_path: Path,
                 tools: str = "read,bash,edit,write"):
        self.cwd = Path(cwd)
        self.model = model
        self.log_path = Path(log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._log = self.log_path.open("ab")
        cmd = [
            "pi", "--mode", "rpc", "--no-session", "--offline",
            "--agent-dir", str(agent_dir),
            "--provider", "magpie", "--model", model, "--thinking", thinking,
            "--system-prompt", str(system_prompt),
            "--tools", tools,
            "--no-extensions", "--no-mcp", "--no-context-files",
            "--no-prompt-templates", "--no-themes",
        ]
        for sp in skill_paths:
            cmd.extend(["--skill", str(sp)])
        # Explicitly load the sandbox guard (explicit --extension still works
        # with --no-extensions; it only disables discovery/builtins).
        guard = Path(__file__).with_name("pi_sandbox_guard.ts")
        if guard.exists():
            cmd.extend(["--extension", str(guard)])
        env = os.environ.copy()
        env["HOME"] = str(home_dir)
        env["PI_OFFLINE"] = "1"
        env.pop("PI_CODING_AGENT_SESSION_DIR", None)
        self.cmd = cmd
        self.proc = subprocess.Popen(
            cmd, cwd=str(self.cwd), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=self._log, env=env, bufsize=-1,
        )
        self._q: queue.Queue = queue.Queue()
        self._req = 0
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()
        self._closed = False

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                # Streaming deltas and partial tool outputs dominate the wire
                # volume (~90%+ of bytes) and are not used by the harness:
                # message_end carries the final message, tool_execution_start
                # carries tool args, and tool_execution_end carries the final
                # tool result. Skipping them avoids JSON parsing/retaining
                # megabytes per prompt under parallel load.
                if line.startswith(b'{"type": "message_update"') or line.startswith(b'{"type": "tool_execution_update"'):
                    continue
                try:
                    self._q.put(json.loads(line.decode("utf-8", "replace")))
                except Exception as exc:  # pragma: no cover - protocol corruption
                    self._q.put({"_protocol_error": f"{type(exc).__name__}: {exc}", "_raw": line[:500].decode("utf-8", "replace")})
        finally:
            self._q.put(None)

    def _send(self, record: dict) -> None:
        if self.proc.stdin is None:
            raise PiRPCError("pi stdin is closed")
        try:
            self.proc.stdin.write((json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise PiRPCError(f"cannot write to pi: {type(exc).__name__}: {exc}") from None

    def _next(self, timeout: float) -> dict:
        try:
            rec = self._q.get(timeout=max(0.01, timeout))
        except queue.Empty:
            raise PiRPCError("timed out waiting for pi") from None
        if rec is None:
            code = self.proc.poll()
            raise PiRPCError(f"pi exited unexpectedly (exit={code}); see {self.log_path}")
        if "_protocol_error" in rec:
            raise PiRPCError(f"invalid pi JSONL: {rec['_protocol_error']}")
        return rec

    def _command(self, command: str, *, timeout_s: float = 60.0, **fields: Any) -> dict:
        self._req += 1
        rid = f"req-{self._req}"
        self._send({"id": rid, "type": command, **fields})
        deadline = time.monotonic() + timeout_s
        while True:
            rec = self._next(deadline - time.monotonic())
            if rec.get("type") == "response" and rec.get("id") == rid:
                if not rec.get("success"):
                    raise PiRPCError(f"pi command {command} failed: {rec.get('error')}")
                return rec.get("data") or {}

    def new_session(self) -> None:
        data = self._command("new_session")
        if data.get("cancelled"):
            raise PiRPCError("pi refused to start a new session")

    def stats(self) -> dict:
        return self._command("get_session_stats")

    def messages(self) -> list[dict]:
        return self._command("get_messages").get("messages", [])

    @staticmethod
    def _text_of(message: dict) -> str:
        content = message.get("content") or []
        if isinstance(content, str):
            return content
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "\n".join(parts)

    def prompt(self, message: str, *, timeout_s: float = 900.0, budget=None) -> dict:
        """Send one prompt in a fresh pi session and return usage + final text.

        If ``budget`` is provided, checks after every completed assistant call
        and sends abort before any further provider call once the stop threshold
        would be reached.
        """
        self._req += 1
        rid = f"req-{self._req}"
        started = time.monotonic()
        deadline = started + timeout_s
        events: list[dict] = []
        self._send({"id": rid, "type": "prompt", "message": message})
        accepted = None
        settled = False
        aborted_by_guard = False
        abort_sent = False
        last_assistant: dict = {}
        live_cost = 0.0
        live_cost_cny = 0.0
        live_tokens: dict[str, int] = {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0, "total": 0}
        try:
            while not settled:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise PiRPCError("timed out waiting for agent_settled", cost_usd=live_cost, tokens=live_tokens)
                rec = self._next(remaining)
                rtype = rec.get("type")
                if rtype in ("tool_execution_start", "error", "extension_error",
                             "auto_retry_start", "auto_retry_end"):
                    events.append(rec)
                elif rtype == "message_end" and (rec.get("message") or {}).get("role") == "assistant":
                    events.append(rec)
                elif rtype == "tool_execution_end":
                    # Keep only a compact outcome. It lets the post-hoc audit
                    # distinguish a real out-of-sandbox call from an attempt
                    # blocked by the evaluation sandbox guard, and keeps logs
                    # small even when a tool returned large content.
                    result = rec.get("result")
                    text = ""
                    if isinstance(result, dict):
                        content = result.get("content")
                        if isinstance(content, list):
                            text = " ".join(
                                str(b.get("text", "")) for b in content
                                if isinstance(b, dict) and b.get("type") == "text"
                            )
                        elif isinstance(content, str):
                            text = content
                    events.append({
                        "type": "tool_execution_end",
                        "toolCallId": rec.get("toolCallId"),
                        "toolName": rec.get("toolName"),
                        "isError": bool(rec.get("isError")),
                        "resultText": text[:800],
                        "durationMs": rec.get("durationMs"),
                    })
                if rtype == "response" and rec.get("id") == rid:
                    if not rec.get("success"):
                        raise PiRPCError(f"pi prompt failed: {rec.get('error')}")
                    accepted = rec.get("data", {}).get("disposition")
                    if accepted == "handled":
                        raise PiRPCError("pi handled the prompt as a command; no agent run started")
                elif rtype == "message_end":
                    msg = rec.get("message") or {}
                    if msg.get("role") == "assistant":
                        last_assistant = msg
                        usage = msg.get("usage") or {}
                        cost = float((usage.get("cost") or {}).get("total", 0) or 0)
                        live_cost += cost
                        cny = cny_cost_from_pi_usage(self.model, usage)
                        if cny is None:
                            cny = cost * config.USD_CNY_RATE
                        live_cost_cny += cny
                        for key in ("input", "output", "cacheRead", "cacheWrite"):
                            live_tokens[key] = live_tokens.get(key, 0) + int(usage.get(key, 0) or 0)
                        live_tokens["total"] = live_tokens.get("total", 0) + int(usage.get("totalTokens", 0) or 0)
                        if budget is not None and not abort_sent and budget.at_stop(budget.total_cny + live_cost_cny):
                            abort_sent = True
                            aborted_by_guard = True
                            self._send({"type": "abort"})
                elif rtype == "agent_settled":
                    settled = True
        except PiRPCError as exc:
            if exc.cost_usd == 0 and live_cost:
                exc.cost_usd = live_cost
                exc.tokens = live_tokens
            raise

        # Session stats are authoritative and include compaction/retry usage.
        try:
            stats = self.stats()
        except PiRPCError:
            stats = {"cost": live_cost, "tokens": live_tokens}
        cost_usd = float(stats.get("cost", live_cost) or 0.0)
        tokens = stats.get("tokens") or live_tokens
        last = last_assistant
        text = self._text_of(last)
        stop_reason = last.get("stopReason")
        error_message = last.get("errorMessage")
        ok = (
            accepted in ("started", "queued")
            and not aborted_by_guard
            and stop_reason not in ("error", "aborted")
        )
        return {
            "ok": ok,
            "accepted": accepted,
            "aborted_by_guard": aborted_by_guard,
            "stop_reason": stop_reason,
            "error": error_message,
            "text": text,
            "cost_usd": cost_usd,
            "tokens": tokens,
            "context_usage": stats.get("contextUsage"),
            "elapsed_s": round(time.monotonic() - started, 3),
            "events": events,
        }

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except Exception:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)
        try:
            if self.proc.stdout is not None:
                self.proc.stdout.close()
        except Exception:
            pass
        try:
            self._log.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
