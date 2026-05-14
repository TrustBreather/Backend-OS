from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from utils.ticket_utils import get_ticket_info

router = APIRouter(tags=["Public Access"])

@router.get("/v1/public/files/{ticket}", include_in_schema=True)
def get_public_file(ticket: str):
    """Retrieve a file using a public ticket."""
    info = get_ticket_info(ticket)
    if not info:
        raise HTTPException(status_code=404, detail="Ticket invalid or expired")
    
    path = info["path"]
    if not path.exists():
        raise HTTPException(status_code=404, detail="File no longer exists")
    
    return FileResponse(
        path=str(path),
        filename=info["name"],
        media_type=info["type"]
    )
