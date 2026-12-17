import os
import shlex
import subprocess


def devices():
    result = subprocess.run(
        ["adb", "devices"], capture_output=True, text=True, check=True, timeout=5
    )
    return [line.split()[0] for line in result.stdout.splitlines() if line.endswith("\tdevice")]


class Adb:
    def __init__(self, serial=None):
        serial = serial or os.getenv("ANDROID_SERIAL")
        if not serial:
            found = devices()
            if len(found) != 1:
                raise RuntimeError("Connect exactly one authorized Android device or use --device")
            serial = found[0]
        self.serial = serial
        self.command = ["adb", "-s", serial]

    def run(self, *args, timeout=8):
        result = subprocess.run([*self.command, *args], capture_output=True, timeout=timeout)
        if result.returncode:
            raise RuntimeError("ADB command failed: " + args[0])
        return result.stdout

    def shell(self, *args, timeout=8):
        return (
            self.run("shell", shlex.join(map(str, args)), timeout=timeout)
            .decode(errors="replace")
            .strip()
        )
