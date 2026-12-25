# Nur signierte Debian-Pakete, keine Downloads aus PyPI
FROM debian:trixie-slim
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates python3 python3-requests \
    && rm -rf /var/lib/apt/lists/*
COPY --chmod=0755 app /app
# Stückliste aller enthaltenen Pakete, passend zu genau diesem Image
RUN --mount=type=bind,source=ci/sbom.py,target=/sbom.py python3 -I -B /sbom.py > /usr/share/zweitalbum.cdx.json
LABEL org.opencontainers.image.source="https://github.com/Dennis1402/Zweitalbum" \
      org.opencontainers.image.description="Sichert Immich-Fotos und -Videos in Google Drive"
EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --start-interval=2s \
    CMD ["python3", "-I", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8090/health', timeout=5)"]
# -I: keine Python-Einstellungen aus der Umgebung, -B: keine Dateien neben dem Code anlegen
ENTRYPOINT ["python3", "-I", "-B", "-u", "/app/zweitalbum.py"]
