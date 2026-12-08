"""Generate through PageTurn's saved desktop provider and model."""
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from langchain_core.messages import AIMessage


class DesktopProviderError(RuntimeError):
    pass


def executable() -> Path:
    configured = os.getenv("PAGETURN_APP_EXE")
    if configured:
        return Path(configured)
    target = Path(__file__).resolve().parents[1] / "src-tauri" / "target"
    name = "pageturn.exe" if os.name == "nt" else "pageturn"
    for profile in ("debug", "release"):
        path = target / profile / name
        if path.is_file():
            return path
    raise DesktopProviderError("Build PageTurn or set PAGETURN_APP_EXE to the updated app executable.")


@dataclass(frozen=True)
class DesktopModel:
    max_tokens: int | None = None

    def invoke(self, prompt: str) -> AIMessage:
        try:
            reply = subprocess.run(
                [str(executable()), "--pageturn-rag-complete"],
                input=json.dumps({"prompt": prompt, "max_tokens": self.max_tokens}),
                capture_output=True, encoding="utf-8", timeout=135,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise DesktopProviderError("Could not complete the request through PageTurn.") from exc
        if reply.returncode:
            raise DesktopProviderError(reply.stderr.strip() or "PageTurn's AI provider failed.")
        try:
            answer = json.loads(reply.stdout)
        except ValueError as exc:
            raise DesktopProviderError("Unexpected response from the PageTurn executable.") from exc
        if not isinstance(answer, str):
            raise DesktopProviderError("PageTurn returned an invalid answer.")
        return AIMessage(content=answer)


llm = DesktopModel()
