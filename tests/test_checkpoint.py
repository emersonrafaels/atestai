"""Checkpoint da execução (backtest): parar no meio, ver o resultado parcial e retomar de onde parou."""

import threading
import time

from fastapi.testclient import TestClient

from atest.api import create_app
from atest.batch import BatchRunner, new_run_id
from atest.database import Database


def _stopped_after_first(cfg, database: Database, ids: list[str]):
    """Roda em ordem de abertura, um chamado de cada vez, e pede a parada assim que o primeiro termina."""
    stop = threading.Event()
    run_id = new_run_id()
    res = BatchRunner(cfg, database=database).run(
        ids, run_id=run_id, chronological=True, same_day_parallel=False, stop=stop,
        on_complete=lambda *_: stop.set(),
    )  # fmt: skip
    return run_id, res


def test_stop_keeps_checkpoint_and_resume_runs_only_the_rest(cfg, demo):
    database = Database(cfg.database_file)
    ids = demo[:5]
    run_id, res = _stopped_after_first(cfg, database, ids)

    # parou: o primeiro está gravado, o resto pendente, e a execução fica interrompida (com resultado parcial)
    assert res.interrupted and len(res.assessments) == 1 and len(res.pending) == len(ids) - 1
    row = database.run(run_id)
    assert row["status"] == "interrupted" and row["tickets"] == sorted(ids)
    first = res.assessments[0].ticket_id
    assert [p.ticket_id for p in database.run_assessments(run_id)] == [first]

    # retoma: só os pendentes rodam; o total junta os de antes e os novos, e a execução termina
    done = BatchRunner(cfg, database=database).run(ids, run_id=run_id, chronological=True, resume=True)
    assert not done.interrupted and sorted(p.ticket_id for p in done.assessments) == sorted(ids)
    stored = [p.ticket_id for p in database.run_assessments(run_id)]
    assert sorted(stored) == sorted(ids) and stored.count(first) == 1  # o primeiro não rodou de novo
    assert database.run(run_id)["status"] == "completed"


def test_orphan_running_runs_become_interrupted(cfg):
    database = Database(cfg.database_file)
    rid = new_run_id()
    database.create_run(rid, mode="simulated", batch_mode="sync", phase=2, environment="test", models={}, tickets=["x"])
    assert rid in database.interrupt_orphan_runs()
    assert database.run(rid)["status"] == "interrupted"


def test_resume_through_the_panel_api(cfg, demo):
    """Execução interrompida (ex.: servidor caiu): o painel mostra parcial com pendentes e retoma pela API."""
    database = Database(cfg.database_file)
    ids = demo[:4]
    run_id, _ = _stopped_after_first(cfg, database, ids)

    c = TestClient(create_app(cfg))
    ex = c.get(f"/api/runs/{run_id}?light=true").json()
    assert ex["status"] == "interrupted"
    assert sorted(t["status"] for t in ex["tickets"].values()) == ["done", "queue", "queue", "queue"]
    assert c.post(f"/api/runs/{run_id}/stop").status_code == 409  # não está rodando

    r = c.post(f"/api/runs/{run_id}/resume")
    assert r.status_code == 200, r.text
    for _ in range(600):
        ex = c.get(f"/api/runs/{run_id}?light=true").json()
        if ex["status"] != "running":
            break
        time.sleep(0.1)
    assert ex["status"] == "completed"
    assert all(t["status"] == "done" for t in ex["tickets"].values())
    assert c.post(f"/api/runs/{run_id}/resume").status_code == 409  # já terminou
