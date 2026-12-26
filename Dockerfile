# Nur signierte Debian-Pakete, keine Downloads aus PyPI
# Fester Stand des Grundimages, Dependabot schlägt neue vor. Sicherheitsupdates kommen trotzdem bei jedem Bauen über apt.
FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
RUN apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends ca-certificates python3 python3-requests \
    && rm -rf /var/lib/apt/lists/*
# 568 ist der Benutzer „apps“ von TrueNAS, dem auch die Daten von Immich normalerweise gehören
RUN groupadd --gid 568 apps \
    && useradd --uid 568 --gid 568 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin apps \
    && install -d -o 568 -g 568 -m 0700 /data
COPY --chmod=0755 app /app
# Stückliste aller enthaltenen Pakete, passend zu genau diesem Image
RUN --mount=type=bind,source=ci/sbom.py,target=/sbom.py python3 -I -B /sbom.py > /usr/share/zweitalbum.cdx.json
LABEL org.opencontainers.image.source="https://github.com/Dennis1402/Zweitalbum" \
      org.opencontainers.image.description="Sichert Immich-Fotos und -Videos in Google Drive"
USER 568:568
EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=10s --start-period=60s --start-interval=2s \
    CMD ["python3", "-I", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8090/health', timeout=5)"]
# -I: keine Python-Einstellungen aus der Umgebung, -B: keine Dateien neben dem Code anlegen
ENTRYPOINT ["python3", "-I", "-B", "-u", "/app/zweitalbum.py"]
