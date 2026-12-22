FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt requirements-embeddings.txt ./
RUN pip install --no-cache-dir -r requirements.txt
# CPU-only PyTorch avoids GPU runtime dependencies. Model is baked in to avoid first-request download.
RUN pip install --no-cache-dir torch --index-url https://download.pytorch.org/whl/cpu && pip install --no-cache-dir -r requirements-embeddings.txt
RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/all-MiniLM-L6-v2')"
COPY tomato ./tomato
COPY static ./static
EXPOSE 8000
CMD ["sh","-c","uvicorn tomato.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
