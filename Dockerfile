# Folder Profiler - hardened image. Standard library only; nothing is pip-installed.
FROM python:3.12-alpine

RUN adduser -D -u 10001 profiler
WORKDIR /app
COPY file_profiler.py cad_scan.py cad_history.py xlsx_min.py scan_docs.json cad_links.py dwg_sheets.py sysmetrics.py diag.py name_anon.py fusion_cloud_profiler.py ext_classes.csv ui.py ./
COPY tests ./tests

ENV PROFILER_IN_DOCKER=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER profiler
# /data = the folder to measure (mount it read-only)   /out = where the metrics zip is written
ENTRYPOINT ["python", "/app/file_profiler.py", "/data", "--out", "/out"]
