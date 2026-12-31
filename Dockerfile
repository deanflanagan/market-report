FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy src/ module structure (the new organized code)
COPY src/ ./src/

# Copy config and tests
COPY config/ ./config/
COPY tests/ ./tests/

CMD ["python", "src/infrastructure/connection.py"]

