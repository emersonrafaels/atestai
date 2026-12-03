"""Leitura de pareceres gravados: campos de uma versão mais nova são ignorados; outros erros continuam subindo."""

import json

import pytest
from pydantic import ValidationError

from atest.batch import BatchRunner
from atest.database import Database


def _rewrite(database: Database, pid: int, change) -> None:
    raw = database._rows("SELECT json FROM assessments WHERE id=?", (pid,))[0]["json"]
    data = json.loads(raw)
    change(data)
    with database._transaction() as c:
        c.execute("UPDATE assessments SET json=? WHERE id=?", (json.dumps(data), pid))


def test_stored_assessment_ignores_fields_from_newer_version(cfg, demo):
    database = Database(cfg.database_file)
    res = BatchRunner(cfg, database=database).run(demo)
    p = next(a for a in res.assessments if a.photos)

    def add_unknown(data):
        data["campo_novo"] = {"x": 1}
        data["photos"][0]["campo_novo_foto"] = "y"

    _rewrite(database, p.record_id, add_unknown)

    loaded = database.assessment(p.record_id)
    assert loaded is not None and loaded.ticket_id == p.ticket_id
    assert len(loaded.photos) == len(p.photos)
    assert any(a.record_id == p.record_id for a in database.run_assessments(res.run_id))

    def break_type(data):
        data["score"] = "abc"

    _rewrite(database, p.record_id, break_type)
    with pytest.raises(ValidationError):
        database.assessment(p.record_id)
