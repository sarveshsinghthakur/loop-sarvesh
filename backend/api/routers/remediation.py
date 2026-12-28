"""Remediation router: propose, apply, records."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend.api.deps import require_token

router = APIRouter(dependencies=[Depends(require_token)])


def svc():
    from backend.services.container import get_services

    return get_services()


class ProposeBody(BaseModel):
    finding: dict
    output_dir: str


@router.post("/propose")
def propose(body: ProposeBody):
    out = Path(body.output_dir)
    out.mkdir(parents=True, exist_ok=True)
    svc().authorize_dir(str(out))
    proposal = svc().remediation.propose_for_finding(body.finding, body.output_dir)
    return {
        "finding_id": proposal.finding_id, "source_path": proposal.source_path,
        "output_path": proposal.output_path, "patch": proposal.patch,
        "changes": proposal.changes, "automatable": proposal.automatable, "reason": proposal.reason,
    }


class ApplyBody(BaseModel):
    proposal: dict
    scan_id: str | None = None
    verify: bool = True


@router.post("/apply")
def apply(body: ApplyBody):
    from backend.remediation.engine import Proposal

    p = Proposal(
        finding_id=body.proposal.get("finding_id", ""),
        source_path=body.proposal["source_path"],
        output_path=body.proposal["output_path"],
        patch=body.proposal["patch"],
        changes=body.proposal.get("changes", []),
        automatable=body.proposal.get("automatable", True),
        reason=body.proposal.get("reason", ""),
    )
    result = svc().remediation.apply(p, verify=body.verify)
    rid = svc().remediation.record(body.scan_id, result)
    return {"id": rid, "status": result.status, "output_path": result.output_path, "report": result.report}


@router.get("/records")
def records():
    return svc().remediation.list_records()