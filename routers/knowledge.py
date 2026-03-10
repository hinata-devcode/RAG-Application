from fastapi import APIRouter, HTTPException, UploadFile, File, Form
from pydantic import BaseModel, Field
from typing import List, Optional, Dict, Any
import tempfile
import os
from pathlib import Path

import vector_db
from document_loaders import load_pdf, load_docx, load_csv, load_txt, load_urls

router = APIRouter(prefix="/api/v1/knowledge", tags=["Knowledge Base"])

# --- DTOs ---

class TeachRequest(BaseModel):
    question: str
    answer: str
    product: str
    access_level: str

class URLIngestRequest(BaseModel):
    urls: List[str]
    product: str
    feature: str
    access_level: str

# --- Endpoints ---

@router.get("/sources")
async def get_sources_endpoint():
    """Returns stats and metadata for all documents in ChromaDB"""
    try:
        source_ids = vector_db.get_all_source_ids()
        total_chunks = vector_db.get_collection_count()
        
        metadata_map = {}
        for sid in source_ids:
            metadata_map[sid] = vector_db.get_source_metadata(sid)
            
        return {
            "source_ids": source_ids,
            "total_chunks": total_chunks,
            "metadata": metadata_map
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.post("/teach")
async def teach_endpoint(req: TeachRequest):
    """Adds a manual Q&A pair correction to ChromaDB"""
    try:
        success = vector_db.add_manual_knowledge(
            question=req.question,
            answer=req.answer,
            product=req.product,
            access_level=req.access_level
        )
        if success:
            return {"status": "success", "message": "Manual knowledge added to database."}
        raise HTTPException(status_code=500, detail="Failed to write to database.")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.delete("/teach/{fix_id}")
async def delete_teach_knowledge(fix_id: str):
    """Deletes a manual override by ID"""
    try:
        success = vector_db.delete_manual_knowledge(fix_id)
        if success:
            return {"status": "success", "message": f"Deleted fix {fix_id}"}
        raise HTTPException(status_code=404, detail="Fix ID not found or could not be deleted.")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/upload/urls")
async def ingest_urls_endpoint(req: URLIngestRequest):
    """Ingest documents from a list of URLs"""
    try:
        total_chunks = 0
        details = []
        for url in req.urls:
            text = load_urls([url])
            if text:
                chunk_count = vector_db.ingest_text(
                    text=text,
                    source_id=url,
                    product=req.product,
                    feature=req.feature,
                    access_level=req.access_level
                )
                total_chunks += chunk_count
                details.append({"url": url, "chunks": chunk_count, "status": "success"})
            else:
                details.append({"url": url, "chunks": 0, "status": "failed"})
                
        return {"total_chunks": total_chunks, "details": details}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/upload/file")
async def ingest_file_endpoint(
    file: UploadFile = File(...),
    product: str = Form(...),
    feature: str = Form(...),
    access_level: str = Form(...)
):
    """Ingest document from uploaded PDF, DOCX, CSV, or TXT"""
    try:
        file_ext = Path(file.filename).suffix.lower()
        source_id = file.filename
        
        with tempfile.NamedTemporaryFile(delete=False, suffix=file_ext) as tmp_file:
            content = await file.read()
            tmp_file.write(content)
            tmp_path = tmp_file.name
        
        try:
            if file_ext == ".pdf":
                text = load_pdf(tmp_path)
            elif file_ext == ".docx":
                text = load_docx(tmp_path)
            elif file_ext == ".csv":
                text = load_csv(tmp_path)
            elif file_ext == ".txt":
                text = load_txt(tmp_path)
            else:
                raise HTTPException(status_code=400, detail=f"Unsupported file type: {file_ext}")
                
            if text:
                chunk_count = vector_db.ingest_text(
                    text=text,
                    source_id=source_id,
                    product=product,
                    feature=feature,
                    access_level=access_level
                )
                return {"message": "success", "source_id": source_id, "chunks": chunk_count}
            else:
                raise HTTPException(status_code=500, detail="Failed to extract text from file.")
        finally:
            os.unlink(tmp_path)
            
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@router.delete("/source/{source_id:path}")
async def delete_source_endpoint(source_id: str):
    """Deletes all chunks linked to a given source_id"""
    try:
        deleted = vector_db.delete_by_source_id(source_id)
        return {"status": "success", "chunks_deleted": deleted}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
