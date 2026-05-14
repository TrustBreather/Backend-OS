from fastapi import APIRouter, HTTPException, Depends, Request
from typing import List, Dict, Any, Optional
import logging
from api.deps import auth_dep
from api.models import Status

router = APIRouter(tags=["Verbs"])

@router.post("/v1/verbs/{verb_id}/execute", dependencies=[Depends(auth_dep)])
def execute_verb(verb_id: str):
    return {"status": "OK", "verb_id": verb_id, "summary": "Verb executed"}
