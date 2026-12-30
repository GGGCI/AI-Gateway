FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
# 只用網域規則,不裝 onnxruntime 和人名模型。要用 ckip 規則時再加
RUN pip install --no-cache-dir "starlette>=0.40" "uvicorn>=0.30" "httpx>=0.27"
RUN mkdir -p /conf && mkdir -m 1777 /conf/data
COPY gateway/ gateway/
COPY mock_gpu.py .
RUN chmod -R a+rX /app   # 用 umask 077 下載的原始碼,容器裡的使用者會讀不到
CMD ["python", "-m", "gateway"]
