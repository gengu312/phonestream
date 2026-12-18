"""Session-scoped routing among explicitly trusted vision profiles."""

import asyncio
import time
from dataclasses import dataclass

import httpx

from phonestream.config import headers, local
from phonestream.models import client


@dataclass
class Health:
    successes: int = 0
    failures: int = 0
    latency: float = 2.0

    def score(self):
        # Smoothed expected seconds per valid prediction, with a cold-start prior.
        return self.latency * (self.successes + self.failures + 2) / (self.successes + 1)

    def record(self, elapsed, success):
        if success:
            self.latency = (self.latency + elapsed) / 2 if self.successes else elapsed
            self.successes += 1
        else:
            self.failures += 1


class DynamicRouter:
    def __init__(self, config, privacy):
        self.settings = config["routing"]
        self.privacy = privacy
        self.catalog = {}
        self.health = {}
        self.cooldown = {}
        self.last_choice = {}

    def eligible(self):
        locked = self.settings["local_only"] or (
            self.privacy.sensitive
            and self.privacy.rules["sensitive_app_policy"] == "enforce_local"
            and not self.privacy.allow
        )
        return {
            name: self.privacy.profiles[name]
            for name in self.settings["profiles"]
            if (not locked or local(self.privacy.profiles[name]))
            and self.cooldown.get(name, 0) <= time.monotonic()
        }

    async def discover(self, name, profile):
        if name in self.catalog or not profile.get("discover", self.settings["discover"]):
            return
        try:
            async with asyncio.timeout(self.settings["discovery_timeout_ms"] / 1000):
                response = await client._http_client().get(
                    profile["base_url"].rstrip("/") + "/models", headers=headers(profile)
                )
            if response.status_code in (404, 405, 501):
                self.catalog[name] = None  # Gateway has no catalog. Use configured IDs.
                return
            response.raise_for_status()
            rows = response.json()["data"]
            if not isinstance(rows, list):
                raise ValueError("Invalid model catalog")
            self.catalog[name] = {row["id"] for row in rows if isinstance(row["id"], str)}
        except (TimeoutError, httpx.HTTPError, KeyError, TypeError, ValueError):
            self.cooldown[name] = time.monotonic() + self.settings["cooldown_s"]

    def ranked(self, profiles, route):
        key = "fast_model" if route == "vlm_fast" else "strong_model"
        candidates = []
        for name, profile in profiles.items():
            model = profile[key]
            ids = self.catalog.get(name)
            if ids is not None and model not in ids:
                continue
            health = self.health.setdefault((name, model), Health())
            candidates.append((name, model, health))
        return sorted(candidates, key=lambda row: row[2].score())

    async def predict(self, tier, predict):
        self.last_choice = {}
        profiles = self.eligible()
        await asyncio.gather(*(self.discover(name, p) for name, p in profiles.items()))
        attempted = set()
        rejected_route = None
        routes = ("vlm_fast", "vlm_strong") if tier == "vlm_fast" else ("vlm_strong",)
        for route in routes:
            for name, model, health in self.ranked(profiles, route):
                if len(attempted) >= self.settings["max_attempts"]:
                    break
                profile = profiles[name]
                identity = (profile["base_url"].rstrip("/"), model)
                if identity in attempted or self.cooldown.get(name, 0) > time.monotonic():
                    continue
                attempted.add(identity)
                if self.privacy.sensitive and not local(profile):
                    self.privacy.warnings.add("Cloud enabled for sensitive context.")
                start = time.monotonic()
                try:
                    async with asyncio.timeout(self.settings["timeout_ms"] / 1000):
                        action = await predict(profile, route)
                except client.InvalidAction:
                    rejected_route = route
                    health.record(0, False)
                    if route == "vlm_fast":
                        break  # Invalid actions require a strong model.
                    continue
                except (httpx.TransportError, TimeoutError, httpx.HTTPStatusError) as exc:
                    if isinstance(exc, httpx.HTTPStatusError):
                        status = exc.response.status_code
                        if status not in (404, 408, 429) and status < 500:
                            raise
                    health.record(0, False)
                    self.cooldown[name] = time.monotonic() + self.settings["cooldown_s"]
                    continue
                health.record(time.monotonic() - start, True)
                self.last_choice = dict(profile=name, model=model, attempts=len(attempted))
                if len(attempted) > 1:
                    self.privacy.warnings.add("Dynamic routing used a fallback model.")
                return route, action
        if rejected_route:
            return rejected_route, {
                "kind": "takeover",
                "text": "No valid prediction within routing limits",
            }
        raise RuntimeError("No eligible vision model available within routing limits")
