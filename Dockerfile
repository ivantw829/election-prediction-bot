FROM python:3.13-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY *.py ./

# 投票紀錄與日誌放在 volume，重建容器也不會遺失
VOLUME ["/app/data", "/app/logs"]

CMD ["python", "bot.py"]
