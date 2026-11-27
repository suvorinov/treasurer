FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY monitor.py web.py ./
COPY templates/ ./templates/

RUN mkdir -p data

# По умолчанию запускаем веб-сервер
CMD ["uvicorn", "web:app", "--host", "0.0.0.0", "--port", "8000"]
