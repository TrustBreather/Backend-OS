from fastapi import APIRouter, HTTPException, Depends, Request
from typing import List, Dict, Any, Optional
import logging
from api.deps import auth_dep
from api.models import Status

router = APIRouter(tags=["Catalog"])

from api.models import (
    CatalogSummaryResponse, CatalogConnectorsResponse, CatalogConnectorInfo
)

logger = logging.getLogger(__name__)

@router.get("/v1/catalog/summary", response_model=CatalogSummaryResponse, dependencies=[Depends(auth_dep)])
def get_catalog_summary():
    """Get catalog summary (connectors/playbooks/verbs loaded)"""
    try:
        from canonical_pipeline import CanonicalPipeline
        
        pipeline = CanonicalPipeline()
        graph = pipeline.process_all()
        
        connectors_loaded = sum(len(pack.connectors) for pack in graph.packs)
        connectors_disabled = sum(len(pack.errors) for pack in graph.packs)
        playbooks_loaded = sum(len(pack.playbooks) for pack in graph.packs)
        verbs_loaded = sum(len(pack.verbs) for pack in graph.packs)
        errors_count = sum(len(pack.errors) for pack in graph.packs)
        
        return CatalogSummaryResponse(
            status="OK",
            connectors_loaded=connectors_loaded,
            connectors_disabled=connectors_disabled,
            playbooks_loaded=playbooks_loaded,
            verbs_loaded=verbs_loaded,
            errors_count=errors_count,
            summary=f"Loaded {connectors_loaded} connectors, {playbooks_loaded} playbooks, {verbs_loaded} verbs"
        )
    except Exception as e:
        logger.error(f"Failed to get catalog summary: {e}")
        return CatalogSummaryResponse(
            status="FAILED",
            connectors_loaded=0,
            connectors_disabled=0,
            playbooks_loaded=0,
            verbs_loaded=0,
            errors_count=0,
            summary=f"Failed to get catalog summary: {e}"
        )

@router.get("/v1/catalog/connectors", response_model=CatalogConnectorsResponse, dependencies=[Depends(auth_dep)])
def list_catalog_connectors():
    """List all connectors in catalog"""
    try:
        from canonical_pipeline import CanonicalPipeline
        
        pipeline = CanonicalPipeline()
        graph = pipeline.process_all()
        
        connectors = []
        for pack in graph.packs:
            for connector in pack.connectors:
                connectors.append(CatalogConnectorInfo(
                    connector_id=connector.connector_id,
                    version=connector.version,
                    status="loaded",
                    digest=connector.digest
                ))
            for error in pack.errors:
                if error.unit.get("kind") == "connector":
                    connectors.append(CatalogConnectorInfo(
                        connector_id=error.unit.get("id", "unknown"),
                        version="unknown",
                        status="disabled",
                        digest=None
                    ))
        
        return CatalogConnectorsResponse(
            status="OK",
            connectors=connectors,
            summary=f"Found {len(connectors)} connectors"
        )
    except Exception as e:
        logger.error(f"Failed to list connectors: {e}")
        return CatalogConnectorsResponse(
            status="FAILED",
            connectors=[],
            summary=f"Failed to list connectors: {e}"
        )

@router.post("/v1/catalog/reload", response_model=CatalogSummaryResponse, dependencies=[Depends(auth_dep)])
def reload_catalog():
    """Reload catalog (reprocess all packs)"""
    try:
        from canonical_pipeline import CanonicalPipeline
        
        pipeline = CanonicalPipeline()
        graph = pipeline.process_all()
        
        connectors_loaded = sum(len(pack.connectors) for pack in graph.packs)
        connectors_disabled = sum(len(pack.errors) for pack in graph.packs)
        playbooks_loaded = sum(len(pack.playbooks) for pack in graph.packs)
        verbs_loaded = sum(len(pack.verbs) for pack in graph.packs)
        errors_count = sum(len(pack.errors) for pack in graph.packs)
        
        return CatalogSummaryResponse(
            status="OK",
            connectors_loaded=connectors_loaded,
            connectors_disabled=connectors_disabled,
            playbooks_loaded=playbooks_loaded,
            verbs_loaded=verbs_loaded,
            errors_count=errors_count,
            summary=f"Reloaded: {connectors_loaded} connectors, {playbooks_loaded} playbooks, {verbs_loaded} verbs"
        )
    except Exception as e:
        logger.error(f"Failed to reload catalog: {e}")
        return CatalogSummaryResponse(
            status="FAILED",
            connectors_loaded=0,
            connectors_disabled=0,
            playbooks_loaded=0,
            verbs_loaded=0,
            errors_count=0,
            summary=f"Failed to reload catalog: {e}"
        )

