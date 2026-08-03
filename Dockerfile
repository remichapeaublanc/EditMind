FROM python:3.11-slim

# FFmpeg for audio/video processing + Intel VAAPI driver for hardware transcoding
RUN apt-get update && \
    apt-get install -y --no-install-recommends ffmpeg intel-media-va-driver && \
    rm -rf /var/lib/apt/lists/*

# Package partagé d'accès BDD — installé ici pour que le container en dispose
# comme les deux autres contextes (Mac, hôte NAS), sans réimplémentation.
COPY editmind_client /tmp/editmind_client
RUN pip install --no-cache-dir /tmp/editmind_client && rm -rf /tmp/editmind_client

# Dépendances web
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

WORKDIR /app

EXPOSE 9010

CMD ["python", "main.py"]
