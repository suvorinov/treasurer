FROM python:3.12-slim
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app/ ./app/
COPY docs/ ./docs/
# В образ нужны только готовые отчёты research H-1 для раздела на /crypto.
COPY research/*.md ./research/
COPY research/dd2_data/*.json ./research/dd2_data/
RUN mkdir -p /app/data
EXPOSE 8000
HEALTHCHECK --interval=45s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=4)"
CMD ["uvicorn","app.app:app","--host","0.0.0.0","--port","8000"]
