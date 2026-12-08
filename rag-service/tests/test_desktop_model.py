"""The service sends only the prompt and response limit over the desktop helper's stdin."""
import json
from types import SimpleNamespace

import pytest

from desktop_model import DesktopModel, DesktopProviderError


def test_generation_uses_desktop_executable(monkeypatch):
    monkeypatch.setenv("PAGETURN_APP_EXE", "PageTurn Test.exe")
    def reply(args, **kwargs):
        assert args == ["PageTurn Test.exe", "--pageturn-rag-complete"]
        assert json.loads(kwargs["input"]) == {"prompt": "Which page?", "max_tokens": 120}
        return SimpleNamespace(returncode=0, stdout='"Page two."', stderr="")
    monkeypatch.setattr("desktop_model.subprocess.run", reply)
    assert DesktopModel(120).invoke("Which page?").content == "Page two."


def test_desktop_provider_error_is_preserved(monkeypatch):
    monkeypatch.setenv("PAGETURN_APP_EXE", "PageTurn Test.exe")
    monkeypatch.setattr("desktop_model.subprocess.run", lambda *args, **kwargs:
                        SimpleNamespace(returncode=1, stderr="Sign in to Claude Code."))
    with pytest.raises(DesktopProviderError, match="Sign in to Claude Code"):
        DesktopModel().invoke("Which page?")
