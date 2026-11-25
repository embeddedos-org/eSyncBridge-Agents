FROM python:3.12-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY main.py .

# Cloud Run Job entrypoint — runs once per invocation, then exits.
ENTRYPOINT ["python", "main.py"]
