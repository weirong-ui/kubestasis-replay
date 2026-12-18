import asyncio

import httpx

from replay import api
from replay.facts import describe
from replay.ingest import KIT, digest
from replay.runners import Config, batch


def test_endpoints(tmp_path, monkeypatch, cases):
    app = api.create_app(db=tmp_path / "cache.db")

    async def check():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1"
        ) as client:
            assert (await client.get("/openapi.json")).json()["info"]["version"] == "0.3.0"
            for cid, v in cases.items():
                assert (await client.get("/cases/" + cid)).json() == v
                page = await client.get("/", params={"case": cid})
                assert page.status_code == 200
                assert "v0.3.0" in page.text
                assert v["question"] in page.text
                if cid == "D02":
                    assert "metrics:49" not in page.text and "decisions_total" not in page.text
            assert (await client.get("/cases/unknown")).status_code == 404
            assert (await client.post("/runs/import", json={})).json()["run_id"] == "dev-v0.1"
            assert (await client.post("/runs/import", json={"path": "file"})).status_code == 422
            req = {"case_id": "D01", "method": "direct"}
            result = (await client.post("/answers", json=req)).json()
            assert result["status"] == "not_configured" and "answer" not in result
            assert (
                await client.get("/answers/" + result["answer_id"] + "/evidence")
            ).status_code == 404
            monkeypatch.setattr(
                api, "attempt", lambda view, *a: {"answer": describe(view), "status": "ok"}
            )
            key = (await client.post("/answers", json=req)).json()["answer_id"]
            cited = (await client.get("/answers/" + key + "/evidence")).json()
            assert cited["case"] == "D01"
            assert len(cited["data"]["samples:102-154"]) == 53
            assert cited["data"]["metrics:49"][0]["decisions_total"] == "54"
            assert (
                await client.post("/answers", json={**req, "max_input": 17000})
            ).status_code == 422
            monkeypatch.setattr(api, "LOCAL", tmp_path)
            batch(tmp_path / "check.jsonl", cases.values(), Config())
            data = {"batch_id": "check", "manifest": digest(KIT / "manifest.json")}
            res = await client.post("/evaluations", json=data)
            assert res.status_code == 200 and "unrun" in res.json()["report"]
            assert (
                await client.post("/evaluations", json={**data, "manifest": "wrong"})
            ).status_code == 409

    asyncio.run(check())
