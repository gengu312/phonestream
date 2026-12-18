import re
from fnmatch import fnmatchcase

from phonestream.config import local


class Privacy:
    def __init__(self, config, profile=None, allow_cloud_sensitive=False):
        self.profiles = config["profiles"]
        self.name = profile or config["general"]["default_profile"]
        self.rules = config["privacy"]
        routing = config.get("routing", {})
        self.local_only = routing.get("enabled") and routing.get("local_only")
        self.allow = allow_cloud_sensitive
        self.sensitive = False
        self.warnings = set()

    def observe(self, package, goal=""):
        if (
            not package
            or any(
                fnmatchcase(package.casefold(), p.casefold())
                for p in self.rules["sensitive_packages"]
            )
            or re.search(
                r"微信|支付宝|银行|密码管理|wechat|alipay|bank|bitwarden|1password", goal, re.I
            )
        ):
            self.sensitive = True

    def select(self):
        profile = self.profiles[self.name]
        if self.local_only and not local(profile):
            raise RuntimeError("Local-only routing cannot use a remote profile")
        policy = self.rules["sensitive_app_policy"]
        if self.sensitive and not local(profile) and policy != "off":
            if policy == "enforce_local" and not self.allow:
                profile = self.profiles[self.rules["local_fallback_profile"]]
                if not local(profile):
                    raise RuntimeError("Sensitive context requires a local fallback")
                self.warnings.add("Sensitive or unknown foreground. Using local profile.")
            else:
                self.warnings.add("Cloud enabled for sensitive context.")
        return profile


class Router:
    def __init__(self):
        self.stalls = 0
        self.previous = None

    def tier(self, profile):
        return (
            "vlm_strong" if self.stalls >= profile.get("escalate_after_stalls", 2) else "vlm_fast"
        )

    def update(self, before, action, after):
        identity = (action["kind"], action.get("points"), action.get("text"))
        stalled = (
            not before.progressed(after) or self.previous == identity or action.get("uncertain")
        )
        self.stalls = self.stalls + 1 if stalled else 0
        self.previous = identity
