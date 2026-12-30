# ThreadLine API — production image (Railway / Fly / any container host).
#
# Builds the frontend bundle into the image: the API serves /api/*, /health,
# /assets/*, and the SPA shell with a client-side route fallback, so the
# single container can host the full application behind a reverse proxy.
#
# Required runtime env (see DEPLOYMENT.md):
#   SOURCE_REPOSITORY_BACKEND=database
#   SEMANTIC_INDEX_BACKEND=persistent
#   BACKGROUND_WORKER_ENABLED=true
#   AUTH_OPEN_BOOTSTRAP=true (first boot only, then false)
# Mount a persistent volume at /data (SOURCE_DATABASE_PATH defaults there).

# ---- Frontend build ----
FROM node:22-slim AS frontend
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# ---- API runtime ----
FROM python:3.13-slim
WORKDIR /srv/threadline
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ ./app/
COPY --from=frontend /build/frontend/dist ./frontend/dist
ENV SOURCE_REPOSITORY_BACKEND=database \
    BACKGROUND_WORKER_ENABLED=true \
    PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
