"""DESCARTAVEL: compara o teste rapido na v21.0 e na v26.0 da Graph API.

Para apagar: este arquivo, a linha dele em main.py e frontend/src/tabs/TmpVersionTest.tsx
(+ a linha em Tracking.tsx).
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app import meta_test
from app.db import get_session
from app.routers.evolution import _cfg, _require_any

router = APIRouter(prefix="/api/tmp-version-test", tags=["tmp"])

VERSIONS = ["v21.0", "v26.0"]


@router.post("/{number_id}")
async def compare(number_id: int, session: AsyncSession = Depends(get_session)):
    number = await _require_any(session, number_id)
    cfg = await _cfg(session, number)
    out = []
    for version in VERSIONS:
        try:
            r = await meta_test.run(
                session, number, {**cfg, "graph_version": version},
                event_name="Lead", test_code=(cfg.get("meta_test_event_code") or "").strip(),
            )
        except meta_test.TestError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        for row in r["results"]:
            out.append({
                "version": version,
                "format": row["format"],
                "event_id": row["payload"]["data"][0]["event_id"],
                "ok": row["ok"],
                "response": row["response"],
            })
    return {"test_code": cfg.get("meta_test_event_code"), "results": out}
