FROM python:3.12-slim

# 避免生成 .pyc 缓存文件，并让 stdout/stderr 实时刷新（容器日志不缓冲）
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY node_healthcheck.py /app/node_healthcheck.py
RUN chmod +x /app/node_healthcheck.py

# 生产安全基线：使用非 root 用户运行容器
RUN useradd -m -u 10001 sre
USER sre

ENTRYPOINT ["python3", "/app/node_healthcheck.py"]
