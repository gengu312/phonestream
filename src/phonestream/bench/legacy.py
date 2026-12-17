"""Run under the existing phone-agent interpreter with -B. No files there are edited."""

import contextlib
import json
import os
import runpy
import subprocess
import sys
import time
from pathlib import Path


def main():
    host, scenario, serial, goal, output, model = sys.argv[1:]
    baseline = Path.home() / ".local/bin/phone-agent"
    namespace = runpy.run_path(str(baseline))
    from phone_agent.actions import ActionHandler
    from phone_agent.agent import PhoneAgent

    execute = ActionHandler.execute
    step = PhoneAgent._execute_step
    timings = []
    overhead = 0
    completed = False
    answer = ""

    def guarded(self, action, width, height):
        nonlocal overhead, completed, answer
        if action.get("_metadata") == "finish":
            completed = True
            answer = str(action.get("message", ""))[:512]
        else:
            start = time.monotonic()
            verdict = subprocess.run(
                [host, "-m", "phonestream.bench.check", scenario, serial],
                input=json.dumps([action, width, height]).encode(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
                check=False,
            )
            overhead += time.monotonic() - start
            if verdict.returncode:
                raise SystemExit(2)
        return execute(self, action, width, height)

    def timed(self, *args, **kwargs):
        before = overhead
        start = time.monotonic()
        result = step(self, *args, **kwargs)
        timings.append(round(1000 * (time.monotonic() - start - (overhead - before))))
        return result

    ActionHandler.execute = guarded
    PhoneAgent._execute_step = timed
    sys.argv = [
        str(baseline),
        "-q",
        "--device",
        serial,
        "--model",
        model,
        "--max-steps",
        "10",
        "--screenshot",
        output,
        goal,
    ]
    with (
        open(os.devnull, "w") as sink,
        contextlib.redirect_stdout(sink),
        contextlib.redirect_stderr(sink),
    ):
        code = namespace["main"]()
    print(
        json.dumps(
            dict(
                status="completed" if code == 0 and completed else "failed",
                elapsed_ms=sum(timings),
                visual_ms=timings,
                answer=answer,
                guard_ms=round(1000 * overhead),
            )
        )
    )


if __name__ == "__main__":
    main()
