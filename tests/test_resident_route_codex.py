"""Resident routing must inspect the actual adapter state, not a stale cache."""
import pytest
import threading
import time
from types import SimpleNamespace

from bonsai_office.model.resident import ResidentClient, ResidentError


def test_set_lora_repairs_state_changed_by_another_client(monkeypatch):
    client = ResidentClient("http://127.0.0.1:18799")
    state = {0: 1.0}
    client._current = {0: 0.0}
    monkeypatch.setattr(client, "adapters", lambda: [{"id": 0, "scale": state[0]}])

    def call(path, payload):
        assert path == "/lora-adapters"
        state.update({x["id"]: x["scale"] for x in payload})

    monkeypatch.setattr(client, "_call", call)
    _, applied = client.set_lora(None)
    assert state == {0: 0.0}
    assert applied == state


def test_set_lora_fails_if_requested_id_is_not_loaded(monkeypatch):
    client = ResidentClient("http://127.0.0.1:18799")
    monkeypatch.setattr(client, "adapters", lambda: [{"id": 0, "scale": 0.0}])
    monkeypatch.setattr(client, "_call", lambda *_: None)
    with pytest.raises(ResidentError):
        client.set_lora(7)


def test_switch_and_generation_are_serialized_between_clients(monkeypatch):
    state = {"adapter": None}
    first_generating = threading.Event()
    errors = []
    clients = [ResidentClient("http://127.0.0.1:18799"),
               ResidentClient("http://localhost:18799")]

    for client in clients:
        def switch(adapter):
            state["adapter"] = adapter
            return 0.0, {0: 1.0 if adapter == 0 else 0.0}

        def generate(prompt, **kwargs):
            expected = 0 if prompt == "chart" else None
            if prompt == "chart":
                first_generating.set()
                time.sleep(0.1)
            assert state["adapter"] == expected
            return {"text": prompt}

        monkeypatch.setattr(client, "set_lora", switch)
        monkeypatch.setattr(client, "generate", generate)

    def run(client, adapter, prompt):
        try:
            client.generate_for_adapter(adapter, prompt, n_predict=1)
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=run, args=(clients[0], 0, "chart"))
    second = threading.Thread(target=run, args=(clients[1], None, "docx"))
    first.start()
    assert first_generating.wait(2)
    second.start()
    first.join(2)
    second.join(2)
    assert not first.is_alive() and not second.is_alive()
    assert not errors, errors


def test_runtime_uses_atomic_route_and_generate(monkeypatch):
    from bonsai_office.model import runtime

    seen = []

    class Client:
        def generate_for_adapter(self, adapter, prompt, **kwargs):
            seen.append((adapter, prompt))
            return {"text": "ok"}, 1.0, {0: 1.0}

    monkeypatch.setattr(runtime, "_resident_client", lambda _: Client())
    spec = SimpleNamespace(base_url="http://127.0.0.1:18799", lora_id=0)
    result = runtime._generate_resident(spec, "prompt", n_predict=1, seed=42,
                                        grammar_path=None, repeat_penalty=None,
                                        timeout=10, capture_backend=False)
    assert seen == [(0, "prompt")]
    assert result["lora_scale_after"] == {0: 1.0}
