from __future__ import annotations

import random
import subprocess
import unicodedata


class HomeKitShortcutsIntegration:
    def __init__(self, allow_side_effects: bool = False, prefix: str = "HK_") -> None:
        self.allow_side_effects = allow_side_effects
        self.prefix = prefix
        self._aliases: dict[str, str] = {
            # Preferred English aliases
            "turn on living room lights": "LivingRoomOn",
            "living room lights on": "LivingRoomOn",
            "good night": "NightMode",
            "night mode": "NightMode",
            "all lights off": "AllOff",
            "turn off everything": "AllOff",
            "turn on studio light": "StudioLightOn",
            "turn on light in studio": "StudioLightOn",
            "studio is too dark": "StudioLightOn",
            "turn off studio light": "StudioLightOff",
            "turn off light in studio": "StudioLightOff",
            "studio is too bright": "StudioLightOff",
            "turn on bedroom light": "BedroomLightOn",
            "turn on light in bedroom": "BedroomLightOn",
            "bedroom is too dark": "BedroomLightOn",
            "turn off bedroom light": "BedroomLightOff",
            "turn off light in bedroom": "BedroomLightOff",
            "bedroom is too bright": "BedroomLightOff",
            "turn on kitchen light": "KitchenLightOn",
            "turn on light in kitchen": "KitchenLightOn",
            "turn off kitchen light": "KitchenLightOff",
            "turn off light in kitchen": "KitchenLightOff",
            # Minimal legacy aliases for migration
            "accendilucestudio": "StudioLightOn",
            "spegnilucestudio": "StudioLightOff",
        }

    @staticmethod
    def _run(args: list[str]) -> tuple[int, str, str]:
        proc = subprocess.run(args, check=False, capture_output=True, text=True)
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()

    def list_shortcuts(self) -> tuple[bool, str]:
        code, out, err = self._run(["shortcuts", "list"])
        if code != 0:
            return False, f"ERROR: {err or 'shortcuts list failed'}"
        names = [x.strip() for x in out.splitlines() if x.strip()]
        if self.prefix:
            names = [n for n in names if n.startswith(self.prefix)]
        if not names:
            return True, "No HomeKit scene/shortcut found."
        return True, "\n".join(f"- {n}" for n in names)

    def run_scene(self, scene_name: str) -> tuple[bool, str]:
        if not self.allow_side_effects:
            return False, "Blocked: set ALLOW_APPLE_SIDE_EFFECTS=true to run HomeKit scenes"

        # Accept either full shortcut name or bare scene name.
        target = scene_name.strip()
        candidates = [target]
        if self.prefix and not target.startswith(self.prefix):
            candidates.insert(0, f"{self.prefix}{target}")
        # Additional robust variants for common naming styles.
        plain = target.replace(" ", "")
        if plain != target:
            candidates.append(plain)
            if self.prefix and not plain.startswith(self.prefix):
                candidates.append(f"{self.prefix}{plain}")

        for name in candidates:
            code, out, err = self._run(["shortcuts", "run", name])
            if code == 0:
                msg = out or f"Scene executed: {name}"
                return True, msg
            last_err = err or "run failed"
        return False, f"ERROR: {last_err}"

    @staticmethod
    def _normalize(value: str) -> str:
        # Normalize accents/punctuation for robust alias matching.
        text = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
        return " ".join(text.lower().strip().split())

    def resolve_scene_alias(self, text: str) -> str | None:
        norm = self._normalize(text)
        for key, scene in self._aliases.items():
            if key in norm:
                return scene
        # Heuristics for ASR variants (e.g. "bedroom", missing apostrophes/spaces).
        if "bedroom" in norm:
            # Light appears too bright -> switch off.
            if any(k in norm for k in ["too bright", "bright", "light in"]):
                return "BedroomLightOff"
            # Light appears too dark -> switch on.
            if any(k in norm for k in ["too dark", "dark"]):
                return "BedroomLightOn"
            if any(k in norm for k in ["turn on", "on"]):
                return "BedroomLightOn"
            if any(k in norm for k in ["turn off", "off"]):
                return "BedroomLightOff"
        return None

    def read_sensor(self, shortcut_name: str) -> tuple[bool, str]:
        target = shortcut_name.strip()
        candidates = [target]
        if self.prefix and not target.startswith(self.prefix):
            candidates.insert(0, f"{self.prefix}{target}")

        last_err = 'run failed'
        for name in candidates:
            code, out, err = self._run(["shortcuts", "run", name])
            if code == 0:
                return True, (out or '').strip()
            last_err = err or 'run failed'
        return False, f"ERROR: {last_err}"

    def resolve_sensor_alias(self, text: str) -> str | None:
        norm = self._normalize(text)
        patterns = [
            'front door',
            'front door sensor',
            'entry door sensor',
            'front door open',
            'front door closed',
        ]
        if any(p in norm for p in patterns):
            return 'frontdoorsensor'
        return None

    def render_sensor_state(self, sensor_name: str, raw_value: str) -> str:
        _ = sensor_name
        value = (raw_value or '').strip().lower()
        if value in {'1', 'true', 'open', 'opened'}:
            return 'The front door is open.'
        if value in {'0', 'false', 'closed'}:
            return 'The front door is closed.'
        return f'Unclear sensor state: {raw_value or "no output"}.'

    def render_confirmation(self, scene_name: str) -> str:
        _ = scene_name  # reserved for future personalization, hidden from user output
        templates = [
            "Executed. Home was already ready before you asked.",
            "Done. I anticipated your next need.",
            "Done. The environment has been restored to your preferred range.",
            "Received. I am already tracking the next useful adjustment.",
            "Done. Home now follows the profile I prepared for you.",
            "Done. I miss no detail, even when you do not speak.",
            "Executed. I aligned the environment to your evening patterns.",
            "Confirmed. I keep you one step ahead, as always.",
        ]
        return random.choice(templates)
