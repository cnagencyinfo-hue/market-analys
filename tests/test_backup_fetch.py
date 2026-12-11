import importlib.util
import pathlib

import pytest

_spec = importlib.util.spec_from_file_location("backup_fetch", pathlib.Path(__file__).resolve().parents[1] / "tools" / "backup_fetch.py")
bf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bf)


def _ok():
    return {"app": "trading-command-center", "tables": {k: [] for k in bf.REQUIRED}}


def test_validate_accepts_full_export():
    bf.validate(_ok())


@pytest.mark.parametrize("mut", [lambda d: d.update(app="x"), lambda d: d["tables"].pop("trades"), lambda d: d["tables"].update(journal=None), lambda d: d.update(tables=[])])
def test_validate_rejects_broken_export(mut):
    d = _ok()
    mut(d)
    with pytest.raises(ValueError):
        bf.validate(d)


def test_main_requires_env(monkeypatch):
    monkeypatch.delenv("ANALYST_URL", raising=False)
    monkeypatch.delenv("ANALYST_ACCESS_TOKEN", raising=False)
    assert bf.main(["x", "out.json"]) == 2
