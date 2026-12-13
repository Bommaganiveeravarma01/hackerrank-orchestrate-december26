"""Local model process and explicit fallback. No network or credentials required."""
import json
import os
import platform
import select
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from intent import baseline


def apple_unavailable():
    """Cheap host checks precede the Swift adapter's actual model availability probe."""
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        return "Apple's on-device planner requires a native Apple silicon Mac"
    major = platform.mac_ver()[0].split(".")[0]
    if not major.isdigit() or int(major) < 27:
        return "The Swift adapter requires macOS 27 or later"
    if not shutil.which("swiftc"):
        return "Swift compiler not found"
    return None


class Interpreter:
    """One process per batch, with a separate model session for each request."""

    def __init__(self, engine="auto", *, timeout=60):
        if engine not in ("auto", "apple", "lexical"):
            raise ValueError(f"Unknown planner engine: {engine}")
        self.engine = engine
        self.timeout = timeout
        self.worker = self.tmp = self.fallback_reason = None
        self.warned = False

    def _disable(self, reason):
        self.close(force=True)
        if self.engine == "apple":
            raise RuntimeError(f"{reason}. Use --engine lexical for the offline baseline.")
        self.fallback_reason = reason
        print(f"Planner: {reason}. Using the lexical baseline for this batch.", file=sys.stderr)

    def __enter__(self):
        if self.engine == "lexical":
            return self
        self.fallback_reason = None
        reason = apple_unavailable()
        if reason:
            self._disable(reason)
            return self
        try:
            self.tmp = tempfile.TemporaryDirectory(prefix="ad-planner-")
            executable = Path(self.tmp.name) / "planner"
            source = Path(__file__).with_name("Planner.swift")
            subprocess.run(["swiftc", "-parse-as-library", "-target", "arm64-apple-macosx27.0",
                            str(source), "-o", str(executable)], check=True, timeout=120,
                           capture_output=True)
            self.worker = subprocess.Popen([str(executable)], stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, bufsize=0)
            os.set_blocking(self.worker.stdin.fileno(), False)
            ready = self._exchange()
            if ready.get("ready") is not True:
                raise RuntimeError(ready.get("error", "No local model"))
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
            self._disable(f"Apple model startup failed ({exc})")
        return self

    def close(self, force=False):
        if self.worker is not None:
            worker, self.worker = self.worker, None
            if force and worker.poll() is None:
                worker.kill()
            worker.stdin.close()
            worker.stdout.close()
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
        if self.tmp is not None:
            self.tmp.cleanup()
            self.tmp = None

    def __exit__(self, *args):
        self.close()

    def _exchange(self, job=None):
        """Deadline applies even if the service stalls midway through a JSON line."""
        deadline = time.monotonic() + self.timeout
        src, dst = self.worker.stdout.fileno(), self.worker.stdin.fileno()
        pending = (json.dumps(job, ensure_ascii=False) + "\n").encode() if job else b""
        reply = bytearray()
        while not reply.endswith(b"\n"):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("On-device planner timed out")
            readable, writable, _ = select.select(
                [src], [dst] if pending else [], [], remaining)
            if writable:
                pending = pending[os.write(dst, pending):]
            if readable:
                chunk = os.read(src, 65536)
                if not chunk:
                    raise RuntimeError("On-device planner exited unexpectedly")
                reply.extend(chunk)
                if len(reply) > 1_000_000:
                    raise ValueError("Planner response exceeded the expected size")
        response = json.loads(reply)
        if not isinstance(response, dict):
            raise ValueError("Invalid planner response")
        return response

    def interpret(self, job):
        if self.engine == "lexical" or self.fallback_reason:
            result = interpret_result(job, None)
            result["fallback_reason"] = self.fallback_reason
            return result
        if self.worker is None:
            raise RuntimeError("Open the interpreter with a context manager before use")
        try:
            response = self._exchange(job)
        except (OSError, RuntimeError, ValueError) as exc:
            # Discard a broken worker so a late response cannot leak into another case.
            self._disable(f"Apple planner communication failed ({exc})")
            return interpret_result(job, {"error": self.fallback_reason})
        result = interpret_result(job, response)
        if result["fallback_reason"] and not self.warned:
            print("Planner: an Apple request failed validation or was declined. "
                  "The affected cases use the lexical baseline.", file=sys.stderr)
            self.warned = True
        return result


def interpret_result(job, response):
    """Validate the model boundary. Guesses must never override source facts."""
    attempted = response is not None
    problem = None
    if attempted:
        item = response.get("interpretation", {})
        problem = response.get("error")
        if not problem and (not isinstance(item, dict)
                            or item.get("focus") not in job["quotes"]
                            or item.get("analysis") not in job["tools"]
                            or not isinstance(item.get("check"), str)
                            or not item["check"].strip()):
            problem = "Invalid model output"
    if not attempted or problem:
        item = baseline(job)["interpretation"]
    return {
        "focus": item["focus"], "analysis": item["analysis"], "check": item["check"],
        "engine": "apple" if attempted and not problem else "lexical",
        "fallback_reason": problem,
        "usage": {"provider": "Apple" if attempted else None,
                  "model": "SystemLanguageModel.default" if attempted else None,
                  "calls": int(attempted),
                  "input_tokens": response.get("input_tokens") if attempted else 0,
                  "output_tokens": response.get("output_tokens") if attempted else 0,
                  "api_cost_usd": 0}
    }
