# syntax=docker/dockerfile:1
# Build context: the aitiolin/ folder (see compose.yaml).
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    MPLBACKEND=Agg \
    AITIOLIN_DATA_DIR=/data \
    DJANGO_DEBUG=False

WORKDIR /app/causalproject

# constraints.txt pins every package, including the ones requirements.txt leaves open,
# so this image, CI and a local install compute with the same versions.
COPY causalproject/requirements.txt causalproject/constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt gunicorn -c constraints.txt

# The backend reads these next to the project folder: the version, the bundled
# samples and the frontend lockfile whose hash is recorded in run bundles.
COPY VERSION Churn.csv /app/
COPY examples /app/examples
COPY causal-frontend/package-lock.json /app/causal-frontend/package-lock.json
COPY causalproject /app/causalproject
COPY docker/entrypoint.py /app/docker/entrypoint.py

RUN useradd --create-home --uid 10001 aitiolin \
    && mkdir /data \
    && chown aitiolin:aitiolin /data
USER aitiolin
VOLUME /data
EXPOSE 8000

ENTRYPOINT ["python", "/app/docker/entrypoint.py"]
CMD ["serve"]
