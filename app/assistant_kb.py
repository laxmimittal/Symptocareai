# app/assistant_kb.py
from __future__ import annotations
import os, io, json, re, math, hashlib
from typing import List, Dict, Any, Optional, Tuple
from datetime import datetime

from flask import current_app
from sqlalchemy import text
from . import db

# ---------- Utilities ----------

def _ensure_tables():
    """Create kb_docs and kb_chunks tables if they don't exist (MySQL-safe)."""
    try:
        db.session.execute(text("""
        CREATE TABLE IF NOT EXISTS kb_docs (
            id INT AUTO_INCREMENT PRIMARY KEY,
            doc_id VARCHAR(64) UNIQUE NOT NULL,
            title VARCHAR(255) NOT NULL,
            file_path VARCHAR(512),
            version VARCHAR(32),
            effective_date DATE NULL,
            role_scope VARCHAR(32) DEFAULT 'all',         -- patient|doctor|admin|all
            confidentiality VARCHAR(32) DEFAULT 'public', -- public|internal|restricted
            tags TEXT,
            is_current_version TINYINT(1) DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;"""))

        db.session.execute(text("""
        CREATE TABLE IF NOT EXISTS kb_chunks (
            id INT AUTO_INCREMENT PRIMARY KEY,
            doc_id VARCHAR(64) NOT NULL,
            chunk_index INT NOT NULL,
            section VARCHAR(255),
            chunk_text MEDIUMTEXT,
            embedding_json MEDIUMTEXT, -- list[float] as JSON; keep DB portable
            role_scope VARCHAR(32) DEFAULT 'all',
            confidentiality VARCHAR(32) DEFAULT 'public',
            tags TEXT,
            FOREIGN KEY (doc_id) REFERENCES kb_docs(doc_id) ON DELETE CASCADE
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;"""))
        db.session.commit()
    except Exception:
        db.session.rollback()

def _now_ts() -> str:
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")

# ---------- Chunking ----------

def _split_into_chunks(text: str, max_tokens: int = 900, overlap: int = 120) -> List[Tuple[str, str]]:
    """
    Naive splitter that keeps headings where possible.
    Returns list of (section, chunk_text)
    """
    text = re.sub(r"\r\n?", "\n", text).strip()
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", text) if p.strip()]
    chunks: List[Tuple[str, str]] = []
    buf, sec = [], "General"
    tokens = 0

    def token_len(s: str) -> int:  # rough token estimate
        return max(1, len(s.split()))

    for p in paragraphs:
        # capture headings like "## Title" / "1. Title" / "Section:"
        m = re.match(r"^\s*(#+\s+|[0-9]+\.\s+|[A-Za-z ]+:\s+)(.+)$", p)
        if m and token_len(" ".join(buf)) > 0:
            # flush previous section
            chunk_text = "\n\n".join(buf).strip()
            forcut = chunk_text.split()  # reuse for overlap
            if token_len(chunk_text) > max_tokens:
                # sub-split by words
                start = 0
                while start < len(forcut):
                    end = min(len(forcut), start + max_tokens)
                    sub = " ".join(forcut[start:end])
                    chunks.append((sec, sub))
                    start = max(start + max_tokens - overlap, end)
            else:
                chunks.append((sec, chunk_text))
            buf, tokens = [], 0
        if m:
            sec = m.group(2).strip()
        buf.append(p)
        tokens += token_len(p)

    if buf:
        chunk_text = "\n\n".join(buf).strip()
        if len(chunk_text.split()) > max_tokens:
            words = chunk_text.split()
            start = 0
            while start < len(words):
                end = min(len(words), start + max_tokens)
                sub = " ".join(words[start:end])
                chunks.append((sec, sub))
                start = max(start + max_tokens - overlap, end)
        else:
            chunks.append((sec, chunk_text))
    return chunks

# ---------- Embeddings ----------

def _pseudo_embed(text: str, dim: int = 384) -> List[float]:
    """
    Fallback embedding that doesn't require external API.
    Produces deterministic, cosine-usable vectors.
    """
    h = hashlib.sha256(text.encode("utf-8")).digest()
    vals = list(h) * math.ceil(dim / len(h))
    vec = [float(v)/255.0 for v in vals[:dim]]
    # normalize
    n = math.sqrt(sum(x*x for x in vec)) or 1.0
    return [x/n for x in vec]

def _embed(text: str) -> List[float]:
    """
    Try OpenAI embeddings; fall back to pseudo embedding if no key / error.
    """
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        return _pseudo_embed(text)

    try:
        from openai import OpenAI
        client = OpenAI(api_key=api_key)
        # Safe small model; replace if you prefer
        resp = client.embeddings.create(
            model="text-embedding-3-small",
            input=text[:8000]
        )
        vec = resp.data[0].embedding
        # normalize
        n = math.sqrt(sum(x*x for x in vec)) or 1.0
        return [x/n for x in vec]
    except Exception:
        return _pseudo_embed(text)

def _cosine(a: List[float], b: List[float]) -> float:
    s = sum(x*y for x,y in zip(a,b))
    na = math.sqrt(sum(x*x for x in a)) or 1.0
    nb = math.sqrt(sum(x*x for x in b)) or 1.0
    return s / (na*nb)

# ---------- Ingestion ----------

def _extract_text_from_file(file_bytes: bytes, filename: str) -> str:
    name = filename.lower()
    # PDF
    if name.endswith(".pdf"):
        try:
            import PyPDF2
            reader = PyPDF2.PdfReader(io.BytesIO(file_bytes))
            return "\n\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception:
            pass
    # DOCX
    if name.endswith(".docx"):
        try:
            import docx
            doc = docx.Document(io.BytesIO(file_bytes))
            return "\n\n".join(p.text for p in doc.paragraphs)
        except Exception:
            pass
    # TXT / MD
    try:
        return file_bytes.decode("utf-8", errors="ignore")
    except Exception:
        return ""

def save_doc_and_chunks(
    *, file_bytes: bytes, filename: str, title: str, doc_id: str,
    version: str, effective_date: Optional[str],
    role_scope: str = "all", confidentiality: str = "public",
    tags: List[str] | None = None, storage_dir: str = "knowledge"
) -> None:
    """Store uploaded doc, chunk, embed, persist."""
    _ensure_tables()
    os.makedirs(storage_dir, exist_ok=True)

    # Persist file for viewing
    file_path = os.path.join(storage_dir, f"{doc_id}__{filename}")
    with open(file_path, "wb") as f:
        f.write(file_bytes)

    # Register doc (upsert by doc_id)
    tags_json = json.dumps(tags or [])
    db.session.execute(text("""
        INSERT INTO kb_docs (doc_id, title, file_path, version, effective_date,
                             role_scope, confidentiality, tags, is_current_version)
        VALUES (:doc_id, :title, :file_path, :version, :eff, :role_scope, :conf, :tags, 1)
        ON DUPLICATE KEY UPDATE
            title=VALUES(title), file_path=VALUES(file_path),
            version=VALUES(version), effective_date=VALUES(effective_date),
            role_scope=VALUES(role_scope), confidentiality=VALUES(confidentiality),
            tags=VALUES(tags), is_current_version=1
    """), {
        "doc_id": doc_id, "title": title, "file_path": file_path,
        "version": version, "eff": effective_date,
        "role_scope": role_scope, "conf": confidentiality, "tags": tags_json
    })
    # Delete old chunks for this doc_id
    db.session.execute(text("DELETE FROM kb_chunks WHERE doc_id=:d"), {"d": doc_id})

    # Extract, chunk, embed
    text_raw = _extract_text_from_file(file_bytes, filename)
    chunks = _split_into_chunks(text_raw)
    for idx, (section, chunk_text) in enumerate(chunks):
        emb = _embed(chunk_text)
        db.session.execute(text("""
            INSERT INTO kb_chunks
                (doc_id, chunk_index, section, chunk_text, embedding_json,
                 role_scope, confidentiality, tags)
            VALUES
                (:doc_id, :i, :section, :chunk_text, :emb, :role, :conf, :tags)
        """), {
            "doc_id": doc_id, "i": idx, "section": section, "chunk_text": chunk_text,
            "emb": json.dumps(emb), "role": role_scope, "conf": confidentiality,
            "tags": tags_json
        })
    db.session.commit()

# ---------- Retrieval ----------

def search_sop_chunks(
    query: str, role: str, k: int = 5,
    allowed_conf: Optional[List[str]] = None,
    tags: Optional[List[str]] = None
) -> List[Dict[str, Any]]:
    """Return top-k chunks filtered by role_scope and confidentiality."""
    _ensure_tables()
    allowed_conf = allowed_conf or (["public", "internal"] if role != "patient" else ["public"])
    role = (role or "patient").lower()

    # prepare filter
    role_filter = ("all", role)
    rows = db.session.execute(text("""
        SELECT c.doc_id, c.section, c.chunk_text, c.embedding_json,
               d.title, d.version, d.effective_date, d.role_scope, d.confidentiality
        FROM kb_chunks c
        JOIN kb_docs d ON d.doc_id = c.doc_id
        WHERE c.role_scope IN :role_filter AND d.role_scope IN :role_filter
          AND c.confidentiality IN :allowed_conf AND d.is_current_version = 1
    """), {"role_filter": role_filter, "allowed_conf": tuple(allowed_conf)}).fetchall()

    if not rows:
        return []

    q_emb = _embed(query)
    scored = []
    for r in rows:
        try:
            emb = json.loads(r.embedding_json)
        except Exception:
            continue
        sim = _cosine(q_emb, emb)
        scored.append({
            "score": float(sim),
            "doc_id": r.doc_id, "title": r.title, "version": r.version,
            "effective_date": str(r.effective_date) if r.effective_date else None,
            "section": r.section, "excerpt": r.chunk_text
        })
    scored.sort(key=lambda x: x["score"], reverse=True)
    return scored[:max(1, k)]
